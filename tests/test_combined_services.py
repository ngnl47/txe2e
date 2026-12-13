"""核对 Game/Pvp 分进程与合进程装配；合进程场景同时覆盖玩家操作与受管写回。"""
import json
import subprocess
import time
from urllib.parse import urlsplit

import pytest
from tools.lobby import fight, mailbox, pair
from tools.player import claim


def persisted_roles(ready, expected):
    ids = [role["roleID"] for role in expected]
    script = """print(JSON.stringify(db.roles.find({roleId: {$in: %s}}).toArray().map(r => ({
        roleID: Number(r.roleId), originServerID: Number(r.serverId), level: Number(r.gDMainBattle?.level),
        items: Object.fromEntries(Object.entries(r.items || {}).map(([k,v]) =>
            [k, {itemId: Number(v.itemId), quantity: Number(v.quantity)}]))
    })).sort((a,b) => a.roleID-b.roleID)))""" % json.dumps(ids)
    return json.loads(subprocess.check_output(["docker", "exec", ready["mongoContainer"], "mongosh", "--quiet",
                                               ready["mongoDatabase"], "--eval", script], timeout=10))


def business_registry(records, owners):
    nodes = [r for r in records if r["kind"] == "node"]
    meshes = [r for r in records if r["kind"] == "mesh"]
    assert len(nodes) == len(meshes) == 2
    assert {r["alias"] for r in nodes} == {"game", "pvp"}
    assert all(r["state"] == "work" and r["id"].startswith(owners[r["alias"]]["instanceId"] + ".") for r in nodes)
    ids = {r["id"] for r in nodes}
    assert len(ids) == len({r["endpoint"] for r in nodes}) == 2 and ids == {r["id"] for r in meshes}
    for node in nodes:
        mesh, = [r for r in meshes if r["id"] == node["id"]]
        assert any(s.startswith(node["alias"] + ".") for s in mesh["services"])
        endpoints = [urlsplit(r["endpoint"]) for r in (node, mesh)]
        assert endpoints[0].hostname == endpoints[1].hostname and all(e.port > 0 for e in endpoints)
    routes = {r["alias"]: {entry["i"] for entry in r["routes"]} for r in nodes}
    assert 1091737542 in routes["game"] and -1210558618 in routes["pvp"] and routes["game"].isdisjoint(routes["pvp"])
    return nodes, meshes


@pytest.mark.parametrize("cluster,order", [("game-pvp", ["game", "pvp"]), ("pvp-game", ["pvp", "game"])],
                         indirect=["cluster"])
def test_combined_services(cluster, bot, order):
    ctl, ready, observed, work = cluster
    host = ready["nodes"]["host"]
    assert host["service"] == order and sorted(host["registeredServices"]) == ["game", "pvp"]
    nodes, meshes = business_registry(ready["dueMembers"], dict(game=host, pvp=host))
    observed.update(host=host, nodes=nodes, meshes=meshes)
    managed = order[0] == "game"
    players, ids = pair(bot, ready["nodes"])
    client = observed["client"] = dict(**ids, managedRoles=[], managedRanks=[], rooms=[], final={})
    for side, player in players.items():
        gate = ready["nodes"]["gate-" + side]
        if managed:
            before, reply = claim(player)
            assert not before and len(reply["items"]) == 1
            level = player.call("Role_AdvanceLevel", expectedLevel=0)["level"]
            rank = player.call("Rank_GetServerRank")
            mine = rank["myRank"]
            assert mine["roleId"] == player.role and mine["score"] == level == 1
            assert mine["rank"] > 0 and [r for r in rank["list"] if r["roleId"] == player.role] == [mine]
            client["managedRanks"].append(rank)
            client["managedRoles"].append(dict(roleID=player.role, originServerID=1001, level=level, items=reply["items"]))
            player.op("ack")
            mailbox(gate, 1)
        client["rooms"].append(fight(player))
        player.op("logout")
        client["final"][side] = mailbox(gate, 0)
    assert len({r["roomID"] for r in client["rooms"]}) == 2
    for side in ("a", "b"):
        gate = ready["nodes"]["gate-" + side]
        assert (client[side]["gate"], client[side]["endpoint"], client[side]["gameOwner"]) == (
            gate["instanceId"], gate["wsUrl"], host["instanceId"])
    if managed:
        expected = sorted(client["managedRoles"], key=lambda r: r["roleID"])
        assert len(expected) == len(client["managedRanks"]) == 2
        started = time.monotonic()
        while True:
            before = persisted_roles(ready, expected)
            if before == expected:
                break
            assert time.monotonic() - started < 650, (before, expected)
            time.sleep(3)
        observed.update(fusionWaitSeconds=round(time.monotonic()-started, 2), mongoBeforeStop=before)
        for name in ready["nodes"]:
            assert ctl.request("stop", node=name)["old"]["exitCode"] == 0
        after = observed["mongoAfterStop"] = persisted_roles(ready, expected)
        assert after == expected


@pytest.mark.parametrize("cluster", ["split-services"], indirect=True)
def test_split_services(cluster):
    ctl, ready, observed, _ = cluster
    instances = ready["nodes"]
    order = ["game", "pvp", "gate-a", "gate-b", "login"]
    assert set(instances) == set(order)
    assert len({r["pid"] for r in instances.values()}) == 5
    members = ready["members"]
    ids = {r["instanceId"] for r in instances.values()}
    assert len(ids) == len(members) == 5 and ids == {m["id"] for m in members}
    for name in order:
        instance = instances[name]
        member, = [m for m in members if m["id"] == instance["instanceId"]]
        assert member["services"] == [name.split("-")[0]]
        assert member["status"] == "running" and member["endpoint"] == instance["endpoint"]
        expected = {"gate.websocket": instance["wsUrl"].removeprefix("ws://")} if name.startswith("gate-") else {}
        assert member.get("endpoints", {}) == expected
    assert instances["gate-a"]["wsUrl"] != instances["gate-b"]["wsUrl"]
    nodes, meshes = business_registry(ready["dueMembers"], instances)
    for node in nodes:
        owner = instances[node["alias"]]
        assert (node["id"], node["endpoint"]) == (owner["nid"], owner["dueEndpoint"])
    observed.update(members=members, nodes=nodes, meshes=meshes, exits={})
    for name in reversed(order):
        old = ctl.request("stop", node=name)["old"]
        assert old["instanceId"] == instances[name]["instanceId"] and old["exitCode"] == 0
        observed["exits"][name] = old["exitCode"]

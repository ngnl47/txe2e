"""核对 Game/Pvp 装配、同步 Fusion 跨 Game 读回和 Mongo 延迟写入。"""
from contextlib import ExitStack
import json
import subprocess
import time
from urllib.parse import urlsplit

import pytest
from conftest import players, running_cluster
from tools.check_environment import check_replacement, check_split_members
from tools.fusion import RoleSave, game_metrics, check_game
from tools.fusion_monitor import monitor
from tools.lobby import fight, mailbox, pair
from tools.player import Player, claim


def persisted_roles(ready, expected, timeout=10):
    ids = [role["roleID"] for role in expected]
    script = """print(JSON.stringify(db.roles.find({roleId: {$in: %s}}).toArray().map(r => ({
        roleID: Number(r.roleId), originServerID: Number(r.serverId), level: Number(r.gDMainBattle?.level ?? 0),
        items: Object.fromEntries(Object.entries(r.items || {}).map(([k,v]) =>
            [k, {itemId: Number(v.itemId), quantity: Number(v.quantity)}]))
    })).sort((a,b) => a.roleID-b.roleID)))""" % json.dumps(ids)
    return json.loads(subprocess.check_output(["docker", "exec", ready["mongoContainer"], "mongosh", "--quiet",
                                               ready["mongoDatabase"], "--eval", script], timeout=timeout))


def wait_for_roles(ready, expected, observed):
    started = time.monotonic()
    deadline = started + 650
    # 只有跨 Game 用例取得了原始 Save 排期。交接和监控采集已经消耗了部分延迟。
    due = observed["schedule"]["dueAtMs"] if "schedule" in observed else None
    while True:
        remaining = deadline - time.monotonic()
        assert remaining > 0, expected
        begin = time.time_ns() // 1_000_000
        roles = persisted_roles(ready, expected, timeout=min(20, remaining))
        end = time.time_ns() // 1_000_000
        elapsed = time.monotonic() - started
        assert elapsed < 650, (roles, expected)
        if due is not None:
            if end < due:
                assert roles == observed["mongoAtHandoff"], ("到期前 Mongo 已变化", begin, end, due, roles)
                # 保留完整落在到期前最后 10 秒内的读数，不能把跨越到期点的查询当作证据。
                if begin >= due - 10_000:
                    observed["mongoBeforeDue"] = dict(startedAtMs=begin, readAtMs=end, roles=roles)
                until_window = (due - 10_000 - end) / 1000
                pause = min(30, until_window) if until_window > 0 else min(3, (due - end) / 1000)
                time.sleep(min(pause, 650 - elapsed))
                continue
            assert "mongoBeforeDue" in observed, ("缺少临近到期的 Mongo 基线", begin, end, due)
            if begin < due:
                continue
        if roles == expected:
            if due is not None:
                observed.update(mongoReadStartedAtMs=begin, mongoReadAtMs=end)
            observed.update(fusionWaitSeconds=round(elapsed, 2), mongoBeforeStop=roles)
            return
        # Game/Pvp 合进程用例没有单条排期，沿用相对等待。已明确到期的角色每 3 秒复查。
        time.sleep(min(30 if due is None and elapsed < 560 else 3, 650 - elapsed))


@pytest.fixture
def fusion_environment(inputs, request):
    """只在本轮依赖退出后观察采集失败，不打断业务或修改 Redis 权限。"""
    source = request.config.getoption("--fusion-monitoring")
    with ExitStack() as observers:
        with running_cluster(inputs, request) as state, players(inputs, state[1], state[3]) as bot:
            yield state, bot, source, observers


@pytest.mark.parametrize("fusion_environment", [("account", "--game-metrics")], indirect=True, ids=["account"])
def test_fusion_handoff(fusion_environment, inputs):
    """Mongo 仍是建角基线时换到另一台 Game，验证新进程读到已确认变更并完成回写。"""
    state, bot, source, observers = fusion_environment
    ctl, ready, observed, work = state
    nodes = ready["nodes"]
    assert nodes["first-game"]["metricsUrl"] != nodes["second-game"]["metricsUrl"]
    assert ctl.request("stop", node="second-game")["old"]["exitCode"] == 0
    first = Player(bot, "first")
    credential = "debug:fusion-handoff"
    first.enter(credential, nodes["gate-a"])
    original = observed["original"] = first.identity("fusion-first")
    assert original["gameOwner"] == nodes["first-game"]["instanceId"]
    started = time.time_ns() // 1000000
    before, reward = claim(first)
    assert not before
    assert first.call("Role_AdvanceLevel", expectedLevel=0)["level"] == 1
    save = RoleSave(ready, first.role)
    observed["first"] = save.record(1, reward["items"])
    observed["schedule"] = save.scheduled(started)
    print("Redis 已确认", observed["schedule"], flush=True)
    wait = observers.enter_context(monitor(inputs, source, nodes, work)) if source else None
    observed["publisher"] = game_metrics(nodes["first-game"])
    check_game(observed["publisher"], 0)
    first.op("logout")
    assert ctl.request("stop", node="first-game")["old"]["exitCode"] == 0
    baseline = dict(roleID=first.role, originServerID=1001, level=0, items={})
    observed["mongoAtHandoff"] = persisted_roles(ready, [baseline])
    assert observed["mongoAtHandoff"] == [baseline]
    replacement = ctl.request("start", node="second-game")["new"]
    check_replacement(nodes["second-game"], replacement)
    live = {name: node for name, node in nodes.items() if name != "first-game"}
    live["second-game"] = replacement
    check_split_members(ctl.request("members")["members"], live)
    second = Player(bot, "second")
    second.enter(credential, nodes["gate-b"], first.role)
    restored = observed["restored"] = second.identity("fusion-second")
    assert restored["accountID"] == original["accountID"] and restored["roleID"] == original["roleID"]
    assert restored["gameOwner"] == replacement["instanceId"] != original["gameOwner"]
    assert second.call("Bag_Get")["items"] == reward["items"]
    assert second.call("Role_AdvanceLevel", expectedLevel=1)["level"] == 2
    observed["second"] = save.record(2, reward["items"])
    assert int(observed["second"]["revision"]) == int(observed["first"]["revision"]) + 1
    assert save.scheduled(started) == observed["schedule"]
    second.op("logout")
    if wait:
        wait("handoff")
    expected = [dict(baseline, level=2, items=reward["items"])]
    print("换 Game 后原排期不变，等待 Mongo 自然回写", time.strftime("%H:%M:%S"), flush=True)
    wait_for_roles(ready, expected, observed)
    observed["consumer"] = save.settled(replacement)
    observed["clean"] = save.record(2, reward["items"], clean=True)
    assert observed["clean"]["revision"] == observed["second"]["revision"]
    if wait:
        wait("settled")
    assert ctl.request("stop", node="second-game")["old"]["exitCode"] == 0
    observed["dirtyAfterStop"] = int(save.read("ZCARD", save.index))
    assert observed["dirtyAfterStop"] == 0
    observed["mongoAfterStop"] = persisted_roles(ready, expected)
    assert observed["mongoAfterStop"] == expected


def test_business_registry_observes_each_service():
    host = dict(processId="shared")
    owners = dict(game=host, pvp=host)
    game = dict(id="a", processID="shared", kind="node", alias="game", services=["game"],
                state="work", status="running", entityHost=True, endpoint="127.0.0.1:9200",
                oneway="oneway://127.0.0.1:9300?is_secure=false", routes=[{"i": 1091737542}])
    pvp = dict(game, id="b", alias="pvp", services=["pvp"], endpoint="127.0.0.1:9201",
               oneway="oneway://127.0.0.1:9301?is_secure=false", routes=[{"i": -1210558618}])
    login = dict(id="c", processID="other", services=["login"], status="running", endpoint="")
    assert business_registry([login, pvp, game], owners) == dict(game=game, pvp=pvp)
    for change in (dict(processID="retired"), dict(status="draining"), dict(state="hang"), dict(entityHost=False),
                   dict(id=game["id"]), dict(services=["game"]), dict(endpoint=game["endpoint"]),
                   dict(oneway=game["oneway"]), dict(routes=pvp["routes"] + game["routes"])):
        with pytest.raises(AssertionError):
            business_registry([game, dict(pvp, **change)], owners)


def business_registry(records, owners):
    nodes = [r for r in records if r.get("kind") == "node"]
    assert sorted(r["alias"] for r in nodes) == ["game", "pvp"]
    assert len({r["id"] for r in nodes}) == 2
    addresses = set()
    for node in nodes:
        name = node["alias"]
        assert node["services"] == [name] and node["processID"] == owners[name]["processId"]
        assert node["id"] and node["status"] == "running" and node["state"] == "work"
        assert node.get("entityHost") is True
        # 单向监听与 Unary 公布地址可独立选择网卡，以服务登记核对归属。
        oneway = urlsplit(node["oneway"])
        assert oneway.scheme == "oneway"
        for endpoint in (oneway, urlsplit("//" + node["endpoint"])):
            assert endpoint.hostname and endpoint.port
            addresses.add((endpoint.hostname, endpoint.port))
    assert len(addresses) == 4
    routes = {r["alias"]: {entry["i"] for entry in r["routes"]} for r in nodes}
    assert 1091737542 in routes["game"] and -1210558618 in routes["pvp"] and routes["game"].isdisjoint(routes["pvp"])
    return {r["alias"]: r for r in nodes}


@pytest.mark.parametrize("cluster,order", [("game-pvp", ["game", "pvp"]), ("pvp-game", ["pvp", "game"])],
                         indirect=["cluster"])
def test_combined_services(cluster, bot, order):
    ctl, ready, observed, work = cluster
    host = ready["nodes"]["host"]
    assert host["service"] == order and sorted(host["registeredServices"]) == ["game", "pvp"]
    members = ready["members"]
    assert len(members) == len({r["id"] for r in members}) == 5
    assert {r["processID"] for r in members} == {n["processId"] for n in ready["nodes"].values()}
    business = business_registry(members, dict(game=host, pvp=host))
    observed.update(host=host, members=members)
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
            gate["instanceId"], gate["wsUrl"], business["game"]["id"])
    if managed:
        expected = sorted(client["managedRoles"], key=lambda r: r["roleID"])
        assert len(expected) == len(client["managedRanks"]) == 2
        wait_for_roles(ready, expected, observed)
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
    assert len({r["processId"] for r in instances.values()}) == 5
    members = ready["members"]
    check_split_members(members, instances)
    for name in order:
        instance = instances[name]
        member, = [m for m in members if m["id"] == instance["instanceId"]]
        assert member["services"] == [name.split("-")[0]]
        if name == "login":
            assert not member["endpoint"] and not member.get("oneway")
        elif name.startswith("gate-"):
            assert member["kind"] == "gate" and member["state"] == "work"
            assert member["endpoint"] and urlsplit(member["oneway"]).scheme == "oneway"
        expected = {"gate.websocket": instance["wsUrl"].removeprefix("ws://")} if name.startswith("gate-") else {}
        assert member.get("endpoints", {}) == expected
    assert instances["gate-a"]["wsUrl"] != instances["gate-b"]["wsUrl"]
    business_registry(members, instances)
    observed.update(members=members, exits={})
    for name in reversed(order):
        old = ctl.request("stop", node=name)["old"]
        assert old["instanceId"] == instances[name]["instanceId"] and old["exitCode"] == 0
        observed["exits"][name] = old["exitCode"]

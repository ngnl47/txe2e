"""通过普通制品验证合服生效边界和替代 Game 的只读恢复。"""
import json
import subprocess
import time
from unittest.mock import Mock

import pytest
from conftest import Commands, players
from tools.player import Player


def check_roles(previous, current, increase, owner):
    assert len(previous) == len(current) == 2
    assert {r["originServerID"] for r in current} == {1, 2}
    assert len({r["roleID"] for r in current}) == 2
    assert len({r["accountID"] for r in current}) == 1
    for old, new in zip(previous, current):
        for key in ("roleID", "accountID", "originServerID"):
            assert new[key] == old[key], key
        assert new["level"] == old["level"] + increase
        assert new["instanceID"] == owner


def upgrade(p, level):
    value = p.call("Role_AdvanceLevel", expectedLevel=level)
    assert value["rankUpdated"] and value["level"] == level + 1
    return value["level"]


def phase_level(p, name, previous):
    if name == "before":
        return upgrade(p, upgrade(p, 0))
    # 旧 expectedLevel 仍会补写榜单，不能用升级接口读取上阶段结果。
    rank = p.call("Rank_GetServerRank")
    mine = rank["myRank"]
    assert mine and mine["roleId"] == p.role and mine["rank"] > 0
    assert mine["serverId"] == (1 if name == "restored" else previous["originServerID"])
    assert mine["level"] == mine["score"] == previous["level"]
    assert [r for r in rank["list"] if r["roleId"] == p.role] == [mine]
    if name == "restored":
        return mine["level"]
    return upgrade(p, mine["level"])


def test_restored_does_not_repair_missing_rank():
    p = Mock(role=12)
    mine = dict(roleId=12, level=5, score=5, serverId=1, rank=2)
    p.call.return_value = dict(myRank=mine, list=[mine])
    assert phase_level(p, "restored", dict(level=5, originServerID=2)) == 5
    p.call.assert_called_once_with("Rank_GetServerRank")
    p.call.reset_mock()
    p.call.return_value = dict(myRank=None, list=[])
    with pytest.raises(AssertionError):
        phase_level(p, "restored", dict(level=5, originServerID=2))
    p.call.assert_called_once_with("Rank_GetServerRank")


def check_selection(cross, roles, merged):
    local, other = roles
    assert cross.access["accountId"] == local["accountID"] == other["accountID"]
    visible = sorted((r["roleID"], r["serverID"]) for r in cross.access["roles"])
    expected = roles if merged else [local]
    assert visible == sorted((r["roleID"], r["originServerID"]) for r in expected)
    facts = dict(visibleRoles=visible)
    if not merged:
        # Gate 也将已发 RPC 超时映射为账号错误。这里仅记录选角结果，不推断拒绝原因。
        code = cross.op("selectRole", roleId=other["roleID"], error="account_rejected")
        failed = cross.obs()
        assert failed["connected"] and failed["accountRejects"] == failed["selectAttempts"] == 1
        assert failed["readyCount"] == 0
        status = cross.op("status")
        assert status["roleId"] == status["sessionId"] == 0
        facts["firstSelection"] = dict(roleID=other["roleID"], code=code, generation=failed["generation"],
                                       readyCount=failed["readyCount"], sessionID=status["sessionId"])

    selected = other if merged else local
    status = cross.op("selectRole", roleId=selected["roleID"])
    assert status["roleId"] == selected["roleID"] and status["sessionId"] > 0
    ready = cross.obs()
    assert ready["connected"] and ready["readyCount"] == 1
    assert ready["accountRejects"] == (0 if merged else 1)
    assert ready["selectAttempts"] == ready["accountRejects"] + 1
    if not merged:
        assert ready["generation"] == failed["generation"]
    return dict(facts, selectedRoleID=status["roleId"], sessionID=status["sessionId"],
                generation=ready["generation"], readyCount=ready["readyCount"],
                selectAttempts=ready["selectAttempts"], accountRejects=ready["accountRejects"])


@pytest.mark.parametrize("case", ["separate", "merged", "timeout", "unexpected-ready", "reconnected", "missing-role"])
def test_merge_selection_requires_visible_roles_and_same_connection(case):
    roles = [dict(roleID=i+10, accountID=7, originServerID=i) for i in (1, 2)]
    merged = case == "merged"
    visible = [dict(roleID=11, serverID=1)]
    if merged:
        visible.append(dict(roleID=12, serverID=2))
    bot = Commands(None)
    bot.send = Mock()
    p = Player(bot, "check")
    p.access = dict(accountId=7, roles=[] if case == "missing-role" else visible)

    def ok(**data):
        return dict(ok=True, data=data)

    def observed(generation, attempts, rejects, ready):
        return ok(connected=True, overflow=False, generation=generation, selectAttempts=attempts,
                  accountRejects=rejects, readyCount=ready)

    replies = []
    if not merged:
        replies.extend([dict(ok=False, error=dict(code="deadline_exceeded" if case == "timeout" else "account_rejected")),
                        observed(3, 1, 1, int(case == "unexpected-ready")), ok(roleId=0, sessionId=0)])
    chosen = 12 if merged else 11
    replies.extend([ok(roleId=chosen, sessionId=45),
                    observed(4 if case == "reconnected" else 3, 1 if merged else 2, 0 if merged else 1, 1)])
    bot.wait = Mock(side_effect=replies)
    if case in ("separate", "merged"):
        check = check_selection(p, roles, merged)
        assert check["selectedRoleID"] == chosen
        assert check["accountRejects"] == (0 if merged else 1)
        assert [c.kwargs["roleId"] for c in bot.send.call_args_list if c.args[0] == "player.selectRole"] == (
            [12] if merged else [12, 11])
    else:
        with pytest.raises(AssertionError):
            check_selection(p, roles, merged)


@pytest.mark.parametrize("merge_environment", ["merge"], indirect=True)
def test_merge_continuity(merge_environment, inputs):
    ctl, ready, observed, work = merge_environment
    bundle, _ = inputs
    nodes = ready["nodes"]
    game = nodes["game"]
    config = work / "environment/program/assets/test/app.yml"
    urls = [nodes[n]["httpUrl"] for n in ("login-a", "login-b")]
    assert len(set(urls)) == 2
    members = {name: n["instanceId"] for name, n in nodes.items()}
    phases = observed["phases"] = {}
    previous = []

    def phase(name, effective_at=0):
        merged = name in ("online", "restored")
        now = lambda: time.time_ns() // 1_000_000
        result = phases[name] = dict(phase=name, at=now(), roles=[], ranks=[], loginChecks=[])
        roles = result["roles"]

        def rank_ids(p, server):
            rows = p.call("Rank_GetServerRank")["list"]
            assert all(row["serverId"] == server for row in rows)
            return sorted(row["roleId"] for row in rows)

        with players(inputs, ready, work, f"player-{name}.log") as bot:
            credential = "debug:merge"
            clients = []
            for i, url in enumerate(urls):
                p = Player(bot, f"merge-{i+1}")
                clients.append(p)
                p.enter(credential, role=previous[i]["roleID"] if previous else None, url=url, server=i+1)
                level = phase_level(p, name, previous[i] if previous else None)
                roles.append(dict(roleID=p.role, sessionID=p.sid, accountID=p.access["accountId"], originServerID=i+1,
                                  instanceID=p.identity("merge-acceptance")["gameOwner"], level=level))
            if name == "online":
                generations = [p.obs()["generation"] for p in clients]
                assert now() < effective_at - 1000
                requests = 0
                while now() < effective_at - 500:
                    for p, role in zip(clients, roles):
                        assert rank_ids(p, role["originServerID"]) == [p.role]
                        requests += 1
                    time.sleep(.2)
                time.sleep(max(0, effective_at + 1200 - now()) / 1000)
                for p, role, generation in zip(clients, roles, generations):
                    role["level"] = upgrade(p, role["level"])
                    assert p.identity("merge-acceptance")["gameOwner"] == role["instanceID"]
                    assert p.obs()["generation"] == generation and p.op("status")["sessionId"] == p.sid
                result["online"] = dict(sameConnections=True, generations=generations, effectiveAt=effective_at,
                                        requestsBeforeBoundary=requests, observedAt=now())
            for p, role in zip(clients, roles):
                server = 1 if merged else role["originServerID"]
                ids = rank_ids(p, server)
                assert ids == (sorted(c.role for c in clients) if merged else [p.role])
                result["ranks"].append(dict(originServerID=role["originServerID"], serverID=server, ids=ids))
            for i, url in enumerate(urls):
                cross = Player(bot, f"check-{i}")
                servers = cross.op("servers", loginURL=url)
                assert sorted(servers) == [1, 2, 1001]
                cross.ticket(credential, url=url, server=1)
                cross.connect()
                selection = check_selection(cross, roles, merged)
                result["loginChecks"].append(dict(url=url, serverIDs=servers, **selection))
                cross.op("logout")
        result["clientExitCode"] = bot.child.returncode
        previous[:] = roles
        return roles

    def registered(name):
        rows = ctl.request("members")["members"]
        observed[name] = rows
        assert sorted(r["id"] for r in rows) == sorted(members.values())
        assert all(r["status"] == "running" for r in rows)

    def probe(op, *args, request=None, timeout=20):
        raw = subprocess.check_output([bundle / "merge-observe", op, "--config", config, *args], cwd=work,
                                      text=True, input=json.dumps(request) if request else None, timeout=timeout)
        return json.loads(raw)

    before = phase("before")
    assert all(r["instanceID"] == game["instanceId"] for r in before)
    observed["initialOwners"] = []
    for role in before:
        owner = probe("owner", "--role", str(role["roleID"]))
        assert owner == {"roleID": role["roleID"], "nid": game["nid"]}
        observed["initialOwners"].append(owner)
    effective_at = time.time_ns() // 1_000_000 + 45000
    mapping = {"sourceServerID": 2, "targetServerID": 1, "effectiveAt": effective_at}
    plan = work / "publish.json"
    plan.write_text(json.dumps({"id": 1, "nodes": [mapping]}))
    published = json.loads(subprocess.check_output([bundle / "server-merge", "--config", config, "--file", plan],
                                                   cwd=work, timeout=60))
    observed["published"] = published
    assert (published["id"], published["revision"], published["nodes"]) == (1, 1, [mapping])
    # 沿用原验收的目录缓存刷新窗口，再检查已发布但尚未生效的视图。
    time.sleep(1.1)
    pending = phase("pending", effective_at)
    assert time.time_ns() // 1_000_000 < effective_at
    check_roles(before, pending, 1, game["instanceId"])

    online = phase("online", effective_at)
    check_roles(pending, online, 2, game["instanceId"])
    boundary = phases["online"]["online"]
    assert boundary["sameConnections"] and boundary["requestsBeforeBoundary"] >= 2
    assert phases["online"]["at"] < effective_at == boundary["effectiveAt"] <= boundary["observedAt"]
    registered("onlineMembers")

    expected = {"effectiveAt": effective_at, "roles": [
        dict(id=r["roleID"], accountID=r["accountID"], originServerID=r["originServerID"], level=r["level"])
        for r in online]}
    started = time.monotonic()
    observed["beforeRestart"] = probe("evidence", "--wait-mongo", request=expected, timeout=700)
    observed["storageProbeSeconds"] = round(time.monotonic() - started, 3)
    restart = ctl.request("restart", node="game")
    observed["gameRestart"] = restart
    old, new = restart["old"], restart["new"]
    assert old["instanceId"] == game["instanceId"] and old["exitCode"] == 0
    assert old["instanceId"] != new["instanceId"] and old["nid"] != new["nid"]
    assert old["endpoint"] == new["endpoint"]
    members["game"] = new["instanceId"]
    restored = phase("restored", effective_at)
    check_roles(online, restored, 0, new["instanceId"])
    owners = observed["owners"] = []
    for r in restored:
        owner = probe("owner", "--role", str(r["roleID"]))
        owners.append(owner)
        assert owner == {"roleID": r["roleID"], "nid": new["nid"]}
    observed["afterRestart"] = probe("evidence", request=expected)
    assert observed["afterRestart"] == observed["beforeRestart"]
    registered("restoredMembers")
    for name in reversed(nodes):
        stopped = ctl.request("stop", node=name)["old"]
        assert stopped["exitCode"] == 0 and stopped["instanceId"] == members.pop(name)
    registered("stoppedMembers")


@pytest.mark.parametrize("field,value", [("level", 4), ("instanceID", "old"), ("roleID", 12),
                                         ("originServerID", 2), ("accountID", 2)])
def test_restored_requires_final_role(field, value):
    online = [dict(level=5, instanceID="old", roleID=i + 10, accountID=1, originServerID=i) for i in (1, 2)]
    restored = [dict(r, instanceID="new") for r in online]
    check_roles(online, restored, 0, "new")
    restored[0][field] = value
    with pytest.raises(AssertionError):
        check_roles(online, restored, 0, "new")


def test_online_requires_both_upgrades_after_pending():
    pending = [dict(level=3, instanceID="game", roleID=i, accountID=7, originServerID=i) for i in (1, 2)]
    online = [dict(role, level=5) for role in pending]
    check_roles(pending, online, 2, "game")
    online[1]["level"] -= 1
    with pytest.raises(AssertionError):
        check_roles(pending, online, 2, "game")

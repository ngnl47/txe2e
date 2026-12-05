"""通过普通制品验证合服生效边界和替代 Game 的只读恢复。"""
import json
import os
import subprocess
import time

import pytest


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


@pytest.mark.parametrize("merge_environment", ["merge"], indirect=True)
def test_merge_continuity(merge_environment, inputs):
    ctl, ready, observed, work = merge_environment
    bundle, _ = inputs
    nodes = ready["nodes"]
    game = nodes["game"]
    config = work / "environment/program/assets/test/app.yml"
    urls = [nodes[n]["httpUrl"] for n in ("login-a", "login-b")]
    phases = observed["phases"] = {}
    exits = observed["clientExitCodes"] = {}
    members = {name: n["instanceId"] for name, n in nodes.items()}

    def phase(name, effective_at=0):
        env = dict(os.environ, MERGE_PHASE=name, MERGE_ARTIFACTS=str(work), MERGE_LOGIN_URLS=",".join(urls),
                   MERGE_EFFECTIVE_AT=str(effective_at))
        with (work / f"player-{name}.log").open("w") as log:
            child = subprocess.run(["node", bundle / "merge-player.mjs"], cwd=work, env=env, stdout=log,
                                   stderr=subprocess.STDOUT, timeout=90)
        exits[name] = child.returncode
        child.check_returncode()
        result = json.loads((work / f"client-{name}.json").read_text())
        phases[name] = result
        assert result["phase"] == name
        return result["roles"]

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
    for role in before:
        assert probe("owner", "--role", str(role["roleID"])) == {"roleID": role["roleID"], "nid": game["nid"]}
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
    observed["beforeRestart"] = probe("evidence", "--wait-mongo", request=expected, timeout=700)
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

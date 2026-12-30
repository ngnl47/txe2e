"""保持大厅 WS 在线，重启 Gate 后先检查旧 SID，再新登录。"""
import json
import os
import subprocess

import pytest

from tools.access import read_access, reject_first_login, wait_for_guard
from tools.check_environment import check_replacement, check_split_members, service_instances
from tools.player import Player


def test_gate_replacement_requires_new_process_and_instance():
    old = dict(service="gate", pid=11, processId="a", instanceId="x", endpoint="host:92", wsUrl="ws://host:93")
    new = dict(old, pid=12, processId="b", instanceId="y")
    check_replacement(old, new)
    for change in (dict(processId="a"), dict(instanceId="x"), dict(endpoint="host:94"), dict(wsUrl="ws://host:95")):
        with pytest.raises(RuntimeError):
            check_replacement(old, dict(new, **change))


def test_members_require_complete_retirement_and_readiness():
    nodes = dict(gate=dict(service="gate", processId="b", instanceId="y", endpoint="host:92"))
    live = dict(services=["gate"], processID="b", id="y", endpoint="host:92", status="running", state="work")
    check_split_members([live], nodes)
    stale = dict(live, processID="a", id="x", status="draining")
    for rows in ([live, stale], [dict(live, processID="a")], [dict(live, status="starting")],
                 [dict(live, state="hang")]):
        with pytest.raises(RuntimeError):
            check_split_members(rows, nodes)


@pytest.mark.parametrize("environment", ["lobby", "lobby-combined"], indirect=True)
def test_gate_restart(environment, inputs):
    bot, ctl, ready, observed = environment
    account = "debug:e3-gate"
    url = ready["nodes"]["login"]["httpUrl"]

    def roles():
        ticket = Player(bot, "audit").ticket(account, url=url)
        return [r["roleID"] for r in ticket["roles"]]

    def notification(handle, role, probe):
        topic = f"e3-{probe}"
        handle.call("System_SubscribeNotify", roleId=role, topic=topic)
        start = len(bot.events)
        assert handle.call("System_PublishNotify", roleId=role, topic=topic,
                           content=topic, num=probe)["delivered"] == 1
        pong = handle.call("System_Ping", probeID=probe)
        assert pong["probeID"] == probe and pong["serverTime"] > 0
        notes = [e for e in bot.events[start:] if e["player"] == handle.name and e["channel"] == "lobby" and
                 e["name"] == "GlobalNotify" and e["data"]["content"] == topic and e["data"]["num"] == probe]
        assert len(notes) == 1
        return notes[0]["sequence"]

    original = Player(bot, "old")
    old = original.op("login", credential=account, observe=True)
    rid = old["roleId"]
    assert roles() == [rid]
    bag = original.call("Bag_Get")
    observed["oldNotifyBeforePong"] = notification(original, rid, 11)
    online = original.obs()
    assert online["connected"] and not online["transportClosed"]
    initial = observed["initial"] = read_access(ready, rid)
    assert initial["gate"] == ready["nodes"]["gate"]["instanceId"] and initial["sid"] == old["sessionId"]
    change = ctl.request("restart", node="gate")
    assert change["old"]["pid"] == ready["nodes"]["gate"]["pid"]
    assert change["old"]["exitCode"] == 0
    check_replacement(change["old"], change["new"])
    instances = service_instances(ready)
    check_split_members(ctl.request("members")["members"], dict(instances, gate=change["new"]))
    for name in ("game", "login"):
        os.kill(instances[name]["pid"], 0)
    observed["afterRestart"] = original.op("call", command="System_Ping", args={"probeID": 12}, error="disconnected")
    closed = original.obs()
    assert closed["generation"] == online["generation"] and closed["transportClosed"] and not closed["connected"]
    observed.update(online=online, closed=closed, oldRestore=original.ended())
    original.op("release")

    observed["guard"] = reject_first_login(bot, ready, change["new"], account, initial)
    wait_for_guard()
    # 保护期后重新走完整 Login，普通场景报告实际步骤，检查有没有执行 CreateRole。
    bundle, root = inputs
    run = subprocess.run([bundle / "txbot", "--scenario", "lobby", "--login", url, "--credential", account],
                         cwd=root, capture_output=True, timeout=60, check=True)
    # 普通场景进程的最终一行是结构化报告。
    report = json.loads(run.stdout.splitlines()[-1])
    assert report["status"] == "passed"
    assert report["steps"][:3] == ["HTTP Login", "AccountReady", "Role Ready"]
    assert "CreateRole" not in report["steps"] and "Notify→Pong" in report["steps"]
    observed["reloginSteps"] = report["steps"]
    current = observed["afterRelogin"] = read_access(ready, rid)
    assert current["ticketSeq"] > initial["ticketSeq"]
    assert roles() == [rid]
    replacement = Player(bot, "fresh")
    fresh = replacement.op("login", credential=account)
    assert fresh["roleId"] == rid and fresh["sessionId"] > 0 and fresh["sessionId"] != old["sessionId"]
    assert roles() == [rid]
    assert bag == replacement.call("Bag_Get")
    binding = observed["fresh"] = read_access(ready, rid)
    assert binding["gate"] == change["new"]["instanceId"] and binding["sid"] == fresh["sessionId"]
    assert binding["ticketSeq"] > current["ticketSeq"]
    observed.update(roleId=rid, oldSid=old["sessionId"], freshSid=fresh["sessionId"],
                    rolesAfter=[rid], bag=bag, freshNotifyBeforePong=notification(replacement, rid, 13))

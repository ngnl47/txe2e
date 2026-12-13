"""保持大厅 WS 在线，重启 Gate 后先检查旧 SID，再新登录。"""
import json
import os
import subprocess

import pytest

from tools.player import Player


@pytest.mark.parametrize("environment", ["lobby"], indirect=True)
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
    change = ctl.request("restart", node="gate")
    assert change["old"]["pid"] == ready["nodes"]["gate"]["pid"]
    assert change["old"]["exitCode"] == 0 and change["new"]["pid"] != change["old"]["pid"]
    assert change["new"]["endpoint"] == change["old"]["endpoint"]
    for name in ("game", "login"):
        os.kill(ready["nodes"][name]["pid"], 0)
    observed["afterRestart"] = original.op("call", command="System_Ping", args={"probeID": 12}, error="disconnected")
    closed = original.obs()
    assert closed["generation"] == online["generation"] and closed["transportClosed"] and not closed["connected"]
    observed.update(online=online, closed=closed, oldRestore=original.ended())
    original.op("release")

    # 首次重新登录由普通场景报告实际步骤，可直接检查有没有执行 CreateRole。
    bundle, root = inputs
    run = subprocess.run([bundle / "txbot", "--scenario", "lobby", "--login", url, "--credential", account],
                         cwd=root, capture_output=True, timeout=60, check=True)
    # 普通场景先输出 Due 横幅，进程的最终一行是结构化报告。
    report = json.loads(run.stdout.splitlines()[-1])
    assert report["status"] == "passed"
    assert report["steps"][:3] == ["HTTP Login", "AccountReady", "Role Ready"]
    assert "CreateRole" not in report["steps"] and "Notify→Pong" in report["steps"]
    observed["firstReloginSteps"] = report["steps"]
    assert roles() == [rid]
    replacement = Player(bot, "fresh")
    fresh = replacement.op("login", credential=account)
    assert fresh["roleId"] == rid and fresh["sessionId"] > 0 and fresh["sessionId"] != old["sessionId"]
    assert roles() == [rid]
    assert bag == replacement.call("Bag_Get")
    observed.update(roleId=rid, oldSid=old["sessionId"], freshSid=fresh["sessionId"],
                    rolesAfter=[rid], bag=bag, freshNotifyBeforePong=notification(replacement, rid, 13))

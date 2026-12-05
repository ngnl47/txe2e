"""保持大厅 WS 在线，重启 Gate 后先检查旧 SID，再新登录。"""
import json
import os
import subprocess
import urllib.request

import pytest


def roles(url, credential):
    body = json.dumps({"credential": credential, "serverID": 1001}).encode()
    req = urllib.request.Request(url + "/v1/sessions", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as response:
        return [r["roleID"] for r in json.load(response)["roles"]]


@pytest.mark.parametrize("environment", ["lobby"], indirect=True)
def test_gate_restart(environment, inputs):
    bot, ctl, ready, observed = environment
    account = "debug:e3-gate"
    url = ready["nodes"]["login"]["httpUrl"]

    def call(player, name, **args):
        return bot.request("player.call", player=player, command=name, args=args)

    def notification(handle, role, probe):
        topic = f"e3-{probe}"
        call(handle, "System_SubscribeNotify", roleId=role, topic=topic)
        start = len(bot.events)
        assert call(handle, "System_PublishNotify", roleId=role, topic=topic,
                    content=topic, num=probe)["delivered"] == 1
        pong = call(handle, "System_Ping", probeID=probe)
        assert pong["probeID"] == probe and pong["serverTime"] > 0
        notes = [e for e in bot.events[start:] if e["player"] == handle and
                 e["name"] == "GlobalNotify" and e["data"]["content"] == topic and e["data"]["num"] == probe]
        assert len(notes) == 1
        return notes[0]["sequence"]

    old = bot.request("player.login", player="old", credential=account)
    rid = old["roleId"]
    assert roles(url, account) == [rid]
    bag = call("old", "Bag_Get")
    observed["oldNotifyBeforePong"] = notification("old", rid, 11)
    change = ctl.request("restart", node="gate")
    assert change["old"]["pid"] == ready["nodes"]["gate"]["pid"]
    assert change["old"]["exitCode"] == 0 and change["new"]["pid"] != change["old"]["pid"]
    assert change["new"]["endpoint"] == change["old"]["endpoint"]
    for name in ("game", "login"):
        os.kill(ready["nodes"][name]["pid"], 0)
    observed["afterRestart"] = bot.request("player.call", player="old", command="System_Ping",
                                           args={"probeID": 12}, error="disconnected")
    observed["oldRestore"] = bot.request("player.restore", player="old", error="session_ended")
    bot.request("player.release", player="old")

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
    assert roles(url, account) == [rid]
    fresh = bot.request("player.login", player="fresh", credential=account)
    assert fresh["roleId"] == rid and fresh["sessionId"] > 0 and fresh["sessionId"] != old["sessionId"]
    assert roles(url, account) == [rid]
    assert bag == call("fresh", "Bag_Get")
    observed.update(roleId=rid, oldSid=old["sessionId"], freshSid=fresh["sessionId"],
                    rolesAfter=[rid], bag=bag, freshNotifyBeforePong=notification("fresh", rid, 13))

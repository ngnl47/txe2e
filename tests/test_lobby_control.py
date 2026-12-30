"""从普通 txbot 的 stdin/stdout 观察玩家隔离与原 SID 回放。"""
import json

import pytest
from conftest import Commands
from tools.check_environment import process
from tools.player_checks import require


class LobbyCommands(Commands):
    def receive(self, deadline):
        message = super().receive(deadline)
        raw = json.dumps(message)
        assert "recoveryCredential" not in raw and '"ticket"' not in raw and "debug:control" not in raw
        return message


@pytest.mark.parametrize("cluster", ["lobby", "lobby-combined"], indirect=True)
def test_lobby_control(cluster, inputs):
    _, ready, evidence, work = cluster
    bundle, _ = inputs
    command = [bundle / "txbot", "--run-mode", "stdio", "--login", ready["nodes"]["login"]["httpUrl"]]
    log = work / "player.log"
    with process(command, work, log) as child:
        bot = LobbyCommands(child)
        send, wait, events = bot.send, bot.wait, bot.events

        def call(player, name, **args):
            return bot.request("player.call", player=player, command=name, args=args)

        first = send("player.login", "p1", credential="debug:control-a")
        second = send("player.login", "p2", credential="debug:control-b")
        p1, p2 = wait(first), wait(second)
        require(p1["roleId"] != p2["roleId"], "两个玩家角色相同")
        require(call("p1", "Bag_Get")["items"] is not None, "背包未返回")
        call("p1", "Rank_GetServerRank")
        # 同玩家连续输入的生命周期操作必须按输入顺序执行。
        topic = "control-topic"
        subscribe = send("player.call", "p1", command="System_SubscribeNotify", args={"roleId": p1["roleId"], "topic": topic})
        ping = send("player.call", "p1", command="System_Ping", args={"probeID": 11})
        wait(subscribe)
        # wait 会缓存先收到的其他响应，依次调用 wait 本身不能证明返回顺序。
        assert ping not in bot.results, "同一玩家的 Ping 先于订阅返回"
        require(wait(ping)["probeID"] == 11, "请求关联错误")
        published = call("p2", "System_PublishNotify", roleId=p1["roleId"], topic=topic, content="control-online", num=1)
        require(published["delivered"] == 1, "在线通知未接纳")
        call("p1", "System_Ping", probeID=12)
        require(any(e["name"] == "GlobalNotify" and e["data"]["content"] == "control-online" for e in events), "主动通知未输出")
        before = wait(send("player.status", "p1"))
        wait(send("player.disconnect", "p1"))
        for number in range(1, 4):
            require(call("p2", "System_PublishNotify", roleId=p1["roleId"], content="control-offline", num=number)["delivered"] == 1, "离线通知未接纳")
        restored = wait(send("player.restore", "p1"))
        require(restored["sessionId"] == before["sessionId"], "恢复更换 SID")
        call("p1", "System_Ping", probeID=13)
        replay = [e for e in events if e["name"] == "GlobalNotify" and e["data"]["content"] == "control-offline"]
        require([e["sequence"] for e in replay] == list(range(before["ack"] + 1, before["ack"] + 4)), "最后 Ack 后的序号不连续")
        ack = wait(send("player.ack", "p1"))
        require(ack["ack"] >= before["ack"] + 4, "恢复后的累计 Ack 未推进")
        evidence.update(roles=[p1["roleId"], p2["roleId"]], originalSid=before["sessionId"], restoredSid=restored["sessionId"],
                        beforeAck=before["ack"], ack=ack["ack"], replay=[e["sequence"] for e in replay])
        wait(send("player.release", "p1"))
        require(call("p2", "System_Ping", probeID=14)["probeID"] == 14, "释放玩家影响共享连接")
        bot.request("unknown", error="invalid_command")
        wait(send("player.status", "p2"))
        child.stdin.close()
        require(child.wait(timeout=15) == 0, "EOF 未正常退出")
        for line in child.stdout:
            event = json.loads(line)
            assert event["type"] == "event"
            assert b"recoveryCredential" not in line and b'"ticket"' not in line and b"debug:control" not in line
            events.append(event)
        # 计入 EOF 排水期间的事件，错投给 p2 或重复发给 p1 都必须失败。
        notifications = [e for e in events if e["name"] == "GlobalNotify"]
        assert all(e["channel"] == "lobby" and e["player"] == "p1" for e in notifications)
        assert [(e["data"]["content"], e["data"]["num"]) for e in notifications] == [
            ("control-online", 1), ("control-offline", 1), ("control-offline", 2), ("control-offline", 3)]
    # 成功接入允许静默。标准输出已逐行核对，另查标准错误不泄露登录凭据。
    stderr = log.read_text()
    assert "recoveryCredential" not in stderr and '"ticket"' not in stderr and "debug:control" not in stderr

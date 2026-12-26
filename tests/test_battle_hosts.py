"""直接启动和排水 Pvp 宿主，观察每个玩家的房间、帧与大厅会话。"""
import time

import pytest

from tools.check_environment import check_replacement, check_split_members
from tools.player_checks import (battle_step, check_automatic_start, check_drain_failure, check_expiry,
                                 check_frames, check_retired_resume, consume_battle_batch, require, wait_no_current)


@pytest.mark.parametrize("environment", ["battle-hosts"], indirect=True)
def test_battle_hosts(environment):
    bot, ctl, ready, evidence = environment
    assert ctl.request("stop", node="arena-b")["old"]["exitCode"] == 0
    send, wait, consume, events = bot.send, bot.wait, bot.receive, bot.events
    players = {p: bot.request("player.login", player=p, credential="debug:hosts-" + p) for p in ("p1", "p2")}
    roles = {p: state["roleId"] for p, state in players.items()}
    assert roles["p1"] != roles["p2"]

    def call(player, name, *, deadline=None, **body):
        return bot.request("player.call", player=player, command=name, args=body, deadline=deadline)

    def reject(op, player, **fields):
        bot.request(op, player=player, error="operation_failed", **fields)

    def ended(player, room_id):
        return any(e["channel"] == "battle" and e["player"] == player and e["name"] == "FightRoom_State" and e["data"]["roomId"] == room_id and e["data"]["ended"] for e in events)

    def consume_battle(player, room_id, expected=None, until_end=False):
        deadline = time.monotonic() + (65 if until_end else 15)

        def step(op):
            result = battle_step(send, wait, deadline, op, player)
            require(result["ok"], f"{op} 失败：{result}")
            return result.get("data")

        while True:
            if until_end and ended(player, room_id):
                return
            progress = step("battle.status")
            require(progress["roomId"] == room_id, "战斗进度房间不符")
            if not until_end and expected is None and progress["inputReady"]:
                return
            if expected is None and not until_end and not progress["watermarkFresh"]:
                step("battle.probe")
                if step("battle.status")["inputReady"]:
                    return
            result, found = consume_battle_batch(bot, player, deadline, progress, roles[player], expected)
            if not result["ok"] and until_end:
                check_drain_failure(result, lambda: ended(player, room_id), consume, min(deadline, time.monotonic() + 5))
                return
            require(result["ok"], f"消费战斗帧失败：{result.get('error')}")
            if expected is not None and found:
                return

    def battle_input(code, player, room_id):
        wait(send("battle.probe", player))
        consume_battle(player=player, room_id=room_id)
        req = wait(send("battle.input", player, args={"moveX": 1, "commands": [code]}))
        consume_battle(player, room_id, expected=req)

    # 使用已有逐房覆盖字段，有限验证自动开战；不修改地图源和正式时长。
    automatic = call("p1", "FightRoom_Create", mapID=1002, options={"prepareSeconds": 2, "battleSeconds": 3, "allowUnderfilledStart": True, "allowOwnerStart": False})["state"]
    require(automatic["map"]["mapID"] == 1002 and automatic["map"]["playerCount"] == 4, "第二张地图快照不符")
    require(automatic["stage"] == "preparing", "自动场景未经历准备期")
    auto_id = automatic["roomId"]
    wait(send("battle.enter", "p1", args={"roomId": auto_id}))
    # 只等待服务端阶段通知；不发送 StartFight，也不以失败请求轮询开战。
    deadline = time.monotonic() + 15
    while True:
        fighting = next((e["data"] for e in events if e["channel"] == "battle" and e["player"] == "p1" and e["name"] == "FightRoom_State" and e["data"]["roomId"] == auto_id and e["data"]["stage"] == "fighting"), None)
        if fighting is not None:
            break
        consume(deadline)
    check_automatic_start(automatic, fighting)
    battle_input(18, "p1", auto_id)
    consume_battle("p1", auto_id, until_end=True)
    observed = time.time_ns() // 1_000_000
    check_expiry(fighting, fighting["battleStartsAt"], fighting["battleStartsAt"], observed, (), seconds=3)
    wait_no_current(lambda deadline: call("p1", "FightRoom_Current", deadline=deadline))
    evidence["automaticRoom"] = {"prepared": automatic, "started": fighting, "endedObservedAt": observed}
    rooms = {player: call(player, "FightRoom_Create", mapID=1001)["state"]["roomId"] for player in roles}
    require(len({auto_id, *rooms.values()}) == 3, "自动开战房间与两个玩家房间的 ID 必须互异")
    for player, room_id in rooms.items():
        wait(send("battle.enter", player, args={"roomId": room_id}))
        call(player, "FightRoom_StartFight", roomId=room_id)
        wait(send("battle.probe", player))
        consume_battle(player=player, room_id=room_id)
        battle_input(21 if player == "p1" else 22, player, room_id)
    # 不属于该房间的玩家拿不到新凭据；失败不能破坏自己的连接。
    reject("battle.enter", "p1", args={"roomId": rooms["p2"]})
    battle_input(23, "p1", rooms["p1"])
    evidence["hostARooms"] = rooms
    # 先写入控制命令，让玩家在两个宿主交接期间持续消费帧。
    start_id = ctl.send("start", node="arena-b")
    exit_id = ctl.send("stop", node="arena")
    deadline = time.monotonic() + 35
    while not all(ended(player, rid) for player, rid in rooms.items()):
        require(time.monotonic() < deadline, "A宿主排水未收到两个房间最终状态")
        for player, rid in rooms.items():
            if not ended(player, rid):
                result = wait(send("battle.frames", player), ok=None, deadline=deadline)
                if result["ok"]:
                    progress = wait(send("battle.status", player), deadline=deadline)
                    last, _ = check_frames(result["data"], rid, roles[player], progress["executedFrame"])
                    confirm = wait(send("battle.confirm", player, args={"generation": result["data"]["generation"], "executedFrame": last}), ok=None, deadline=deadline)
                    if not confirm["ok"]:
                        check_drain_failure(confirm, lambda: ended(player, rid), consume, deadline)
                else:
                    check_drain_failure(result, lambda: ended(player, rid), consume, deadline)
    change = ctl.wait(start_id, deadline=deadline)["new"]
    assert change["instanceId"] != ready["nodes"]["arena"]["instanceId"]
    retired = ctl.wait(exit_id, deadline=deadline)["old"]
    assert retired["exitCode"] == 0 and retired["instanceId"] == ready["nodes"]["arena"]["instanceId"]
    check_replacement(ready["nodes"]["arena-b"], change)
    live = {name: node for name, node in ready["nodes"].items() if name != "arena"}
    live["arena-b"] = change
    check_split_members(ctl.request("members")["members"], live)
    # 旧端点已无人监听，KCP 握手超时只能证明未恢复，不能证明在线宿主拒绝了凭据。
    assert retired["kcpEndpoint"] != change["kcpEndpoint"]
    evidence.update(retiredHost=retired["instanceId"], survivingHost=change["instanceId"], retiredResume={})
    for player, rid in rooms.items():
        before = bot.request("battle.status", player=player)
        result = wait(send("battle.resume", player, args={"roomId": rid}), ok=None)
        after = bot.request("battle.status", player=player)
        check_retired_resume(result, rid, before, after)
        evidence["retiredResume"][player] = dict(code=result["error"]["code"], generationBefore=before["generation"],
                                                generationAfter=after["generation"], inputReady=after["inputReady"])
    next_room = call("p2", "FightRoom_Create", mapID=1001)["state"]
    rid = next_room["roomId"]
    wait(send("battle.enter", "p2", args={"roomId": rid}))
    start_sent_at = time.time_ns() // 1_000_000
    next_room = call("p2", "FightRoom_StartFight", roomId=rid)["state"]
    start_received_at = time.time_ns() // 1_000_000
    wait(send("battle.probe", "p2"))
    consume_battle(player="p2", room_id=rid)
    battle_input(31, "p2", rid)
    # 持续显式消费，不能靠堵塞读端制造邮箱溢出来证明自然到期。
    consume_battle(player="p2", room_id=rid, until_end=True)
    ended_at = time.time_ns() // 1_000_000
    check_expiry(next_room, start_sent_at, start_received_at, ended_at, (auto_id, *rooms.values()))
    reject("battle.input", "p2", args={})
    reject("battle.resume", "p2", args={"roomId": rid})
    evidence["hostBRoom"] = {**next_room, "startSentAt": start_sent_at, "startReceivedAt": start_received_at, "endedObservedAt": ended_at}
    for player in roles:
        assert call(player, "System_Ping", probeID=40)["probeID"] == 40
        assert wait(send("player.ack", player))["ack"] > 0
        assert wait(send("player.status", player))["sessionId"] == players[player]["sessionId"]

"""通过普通玩家指令观察同局原票恢复、实时广播与历史帧合流。"""
import time

import pytest


@pytest.mark.parametrize("environment", ["battle"], indirect=True)
def test_battle_resume(environment):
    bot, _, _, observed = environment
    who = {"player": "one"}
    login = bot.request("player.login", **who, credential="debug:e3-battle")
    role = login["roleId"]
    room = bot.request("player.call", **who, command="FightRoom_Create", args={"mapID": 1001})["state"]["roomId"]
    bot.request("battle.enter", **who, args={"roomId": room})
    bot.request("player.call", **who, command="FightRoom_StartFight", args={"roomId": room})
    deadline = time.monotonic() + 15

    def battle(op, **fields):
        return bot.request("battle." + op, deadline=deadline, **who, **fields)

    timing = battle("probe")
    assert timing["networkRTTMicros"] >= 0 and timing["serverProcessingMicros"] >= 0
    initial = battle("status")
    pos = initial["executedFrame"]

    expected = {}

    def consume(state):
        nonlocal pos
        batch = battle("frames")
        assert batch["roomId"] == room and batch["timelineId"] == initial["timelineId"]
        assert batch["generation"] == state["generation"] and batch["frames"]
        for frame in batch["frames"]:
            assert frame["number"] == pos + 1
            pos += 1
            # 单人房仅发送本用例登记的操作，目标帧、玩家和载荷一起核对。
            inputs = frame.get("inputs") or []
            assert all(item["roleID"] == role for item in inputs)
            if pos in expected:
                assert inputs == expected[pos]
            else:
                # 无新指令的帧仍可带玩家持续移动状态。
                assert not any(item.get("commands") for item in inputs)
        confirmed = battle("confirm", args={"generation": state["generation"], "executedFrame": pos})
        assert confirmed["executedFrame"] == pos
        return batch["frames"]

    def send_and_observe(state, code):
        sent = battle("input", args={"moveX": 1, "commands": [code]})
        target = sent["targetFrame"]
        assert target > pos and sent["commands"][0]["code"] == code
        payload = dict(roleID=role, **{k: sent[k] for k in ("inputSeq", "moveX", "moveY", "commands")})
        expected[target] = [payload]
        while pos < target:
            frames = consume(state)
        live = next(f for f in frames if f["number"] == target)
        return sent, live["inputs"][0]

    consume(initial)
    while not battle("status")["inputReady"]:
        consume(initial)
    first, _ = send_and_observe(initial, 8)
    previous, old_live = send_and_observe(initial, 9)
    assert previous["inputSeq"] > first["inputSeq"] >= 1
    before = battle("status")
    battle("disconnect")
    bot.request("player.disconnect", **who)
    time.sleep(0.5)  # 留出真实封帧缺口，验证时读取实际水位。
    deadline = time.monotonic() + 15
    battle("resume", args={"roomId": room})
    restored = battle("status")
    assert restored["generation"] > before["generation"] and restored["executedFrame"] == pos
    assert restored["roomId"] == room and restored["timelineId"] == initial["timelineId"]
    assert not restored["inputReady"] and pos < restored["recoveryFrame"] <= pos + 32
    while battle("status")["sealedFrame"] <= pos + 32:
        time.sleep(0.02)
    merged = battle("catchup")
    # 历史响应先于相邻实时帧到达也合法。只观察水位，不再拉取、不提前确认。
    while merged["receivedFrame"] <= pos + 32:
        time.sleep(0.02)
        merged = battle("status")
    assert merged["generation"] == restored["generation"] and merged["executedFrame"] == pos
    observed.update(before=before, restored=restored, beforeFirstConfirm=merged)
    # 消费至跨过单次历史响应的末帧，实际执行至少一帧来自实时广播。
    until = merged["receivedFrame"]
    while pos < until:
        consume(restored)
    battle("probe")
    state = battle("status")
    while not state["inputReady"]:
        consume(restored)
        state = battle("status")
    assert state["watermarkFresh"]
    sent, live = send_and_observe(restored, 10)
    assert sent["inputSeq"] == 1
    assert sent["commands"][0]["commandID"] == previous["commands"][0]["commandID"] + 1
    observed.update(timing=timing, previousInput=previous, previousLiveInput=old_live,
                    inputReady=state, sent=sent, liveInput=live, lastExecuted=pos)

    sid = bot.request("player.restore", **who)["sessionId"]
    assert sid == login["sessionId"] and sid > 0
    battle("leave")
    rejected = battle("input", args={"moveX": 1, "commands": [11]}, error="operation_failed")
    pong = bot.request("player.call", **who, command="System_Ping", args={"probeID": 32})
    assert pong["probeID"] == 32
    deadline = time.monotonic() + 5
    while True:
        current = bot.request("player.call", **who, command="FightRoom_Current", deadline=deadline)
        if current["status"] == "none":
            break
        time.sleep(0.1)
    observed.update(originalSid=login["sessionId"], restoredSid=sid, afterLeave=rejected,
                    probeID=pong["probeID"], current=current["status"])

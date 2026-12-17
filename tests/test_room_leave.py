"""大厅按需查房间，主动离开、SID 回放和自然终局相互独立。"""
import hashlib
import time

import pytest

from tools.lobby import action, confirmed, current_state, direct, held_frames, mailbox, replay_charge
from tools.player import Player, until
from tools.player_checks import wait_no_current


@pytest.mark.parametrize("cluster", [("room-lifecycle", "--actor-logs")], indirect=True)
def test_room_leave(cluster, bot):
    _, ready, observed, work = cluster
    nodes = ready["nodes"]
    gate = nodes["gate"]
    owner, guest = Player(bot, "owner"), Player(bot, "guest")
    for p in (owner, guest):
        p.enter("debug:leave-" + p.name, gate)
    room = owner.call("FightRoom_Create", mapID=1001)["state"]["roomId"]
    guest.call("FightRoom_Join", roomId=room, team=2)
    start = owner.call("FightRoom_StartFight", roomId=room)["state"]
    members = start["members"]
    assert {(m["roleID"], m["team"], m["left"]) for m in members} == {
        (owner.role, 1, False), (guest.role, 2, False)}
    observed.update(room=room, members=members, sid=owner.sid)

    _, first = action(owner, room, 1, "FightRoom_Act")
    assert current_state(guest, room)["actions"] == first["actions"]
    assert owner.call("FightRoom_Enter", roomId=room)["actions"] == 1
    assert owner.call("FightRoom_Leave", roomId=room)["roomId"] == room
    current = current_state(owner, room)
    assert current["members"] == members and current["actions"] == 1

    # 两端均不订阅房间状态。跨两个低频 Tick，另一成员主动查询，房主只收一次 Ping 响应。
    _, changed = action(guest, room, 2, "FightRoom_Act")
    before = owner.obs()
    ticks = [changed["frame"]]
    for _ in range(2):
        time.sleep(1)
        state = current_state(guest, room)
        assert state["members"] == members and state["actions"] == 2 and state["frame"] > ticks[-1]
        ticks.append(state["frame"])
    owner.ping()
    after = owner.obs()
    observed["onlineLeave"] = dict(guestFrames=ticks, before=before, after=after)
    assert before["connected"] and after["connected"] and before["generation"] == after["generation"]
    assert owner.op("status")["sessionId"] == owner.sid
    assert after["frameCount"] == before["frameCount"] + 1
    assert not bot.events

    back = owner.call("FightRoom_Enter", roomId=room)
    assert back["roomId"] == room and back["actions"] == 2 and back["frame"] >= ticks[-1]
    assert back["expiresAt"] == start["battleEndsAt"]
    _, live = action(owner, room, 3)
    observed["reentry"] = dict(entered=back, frame=live["frame"], actions=live["actions"])

    # 用两条明确的业务通知验证原始帧回放。短断期间房间进度单独通过 Current 恢复。
    owner.op("ack")
    guest.op("ack")
    mailbox(gate, 2)
    owner.op("pause")
    before = owner.obs()
    ack = before["ack"]
    texts = ["暂停消费", "离线期间"]
    direct(guest, owner, texts[0])
    held = held_frames(owner, before, 1)
    original, = owner.frames(held, before["frameCount"], require_raw=True)
    owner.op("disconnect")
    assert not owner.obs()["connected"]
    _, offline = action(guest, room, 4, "FightRoom_Act")
    direct(guest, owner, texts[1])
    guest.op("ack")
    pending = mailbox(gate, 2, charged=None)
    status = owner.op("restore")
    assert status["sessionId"] == owner.sid and status["roleId"] == owner.role
    restored = until(owner.obs, lambda o: o["held"] >= len(texts))
    assert restored["generation"] != held["generation"] and restored["readyCount"] == 1
    assert restored["paused"] and restored["consumed"] == 0 and restored["upAttempts"] == 0
    assert restored["ack"] == restored["restoreAck"] == ack
    replay = owner.frames(restored, require_raw=True)
    assert [f["sequence"] for f in replay] == [ack + 1, ack + 2]
    assert original["raw"] == replay[0]["raw"]
    mailbox(gate, 2, charged=replay_charge(replay))
    owner.op("resume", args={"generation": restored["generation"]})
    events = [owner.take("GlobalNotify") for _ in replay]
    assert [e["sequence"] for e in events] == [f["sequence"] for f in replay]
    assert [e["data"]["content"] for e in events] == texts
    consumed = confirmed(owner, restored)
    assert consumed["upAttempts"] == 0
    observed["replay"] = dict(held=held, pending=pending, restored=restored, consumed=consumed,
                              frames=[dict(sequence=f["sequence"], sha256=hashlib.sha256(f["raw"]).hexdigest())
                                      for f in replay], cleared=mailbox(gate, 2))
    recovered = current_state(owner, room)
    assert recovered["actions"] == offline["actions"] == 4 and recovered["frame"] >= offline["frame"]
    assert recovered["members"] == members

    # 原 SID 恢复后不重发 Enter。房主离开并登出，另一成员保有资格直到自然终局。
    _, last = action(owner, room, 5)
    assert owner.call("FightRoom_Leave", roomId=room)["roomId"] == room
    owner.op("logout")
    remaining = mailbox(gate, 1)
    state = current_state(guest, room)
    assert state["actions"] == 5 and state["members"] == members
    remaining_seconds = start["battleEndsAt"] / 1000 - time.time()
    assert 0 < remaining_seconds <= start["map"]["battleSeconds"]
    time.sleep(remaining_seconds)
    wait_no_current(lambda deadline: guest.op("call", command="FightRoom_Current", deadline=deadline))
    guest.op("ack")
    mailbox(gate, 1)
    assert not bot.events
    log = work / "environment" / nodes["pvp"]["log"]
    marker = f"actor activation kind=fightroom uid={room} state="
    text = until(lambda _: log.read_text(), lambda text: marker + "unloaded" in text)
    assert text.count(marker + "ready") == text.count(marker + "unloaded") == 1
    warnings = [line for line in text.splitlines() if "发送房间通知失败" in line or "not found user's location" in line]
    observed["afterLeaveLogout"] = dict(lastActionFrame=last["frame"], gate=remaining, guestFrame=state["frame"],
                                        roomUnloaded=True, notificationWarnings=len(warnings))
    assert not warnings, warnings[:3]

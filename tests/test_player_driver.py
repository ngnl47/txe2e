"""离线验证系统编排使用的玩家事实，不启动集群。"""
import base64
import time
from unittest.mock import MagicMock, Mock

import pytest

from tools.player import Player, until
from tools.lobby import fight, mailbox, metrics
from conftest import Commands, players


def test_until_shares_deadline_and_rejects_late_success(advance_time):
    p = Player(Mock(), "guest")

    def observation(*args, **kwargs):
        if p.bot.request.call_count == 1:
            return dict(overflow=False, connected=False)
        advance_time(10)
        return dict(overflow=False, connected=True)

    p.bot.request.side_effect = observation
    with pytest.raises(AssertionError, match="期限"):
        until(p.obs, lambda o: o["connected"])
    assert [c.kwargs["deadline"] for c in p.bot.request.call_args_list] == [10., 10.]


def test_until_caps_last_sleep_and_stops_before_another_read(advance_time):
    read = Mock(return_value=False)
    with pytest.raises(AssertionError, match="期限"):
        until(read, bool, deadline=.01)
    read.assert_called_once_with(.01)
    assert time.monotonic() == .01


def test_mailbox_caps_http_timeout_to_remaining_budget(monkeypatch, advance_time):
    def empty(_):
        advance_time(9.75)
        return dict(sessions=0, messages=0)

    fetch = Mock(side_effect=[MagicMock(), TimeoutError])
    monkeypatch.setattr("tools.lobby.urlopen", fetch)
    monkeypatch.setattr("tools.lobby.metrics", empty)
    with pytest.raises(TimeoutError):
        mailbox({"metricsUrl": "unused"}, 1)
    assert [c.kwargs["timeout"] for c in fetch.call_args_list] == pytest.approx([2, .225])


def test_expired_wait_cannot_consume_buffered_results_or_events(advance_time):
    bot = Commands(None)
    bot.pending.add("1")
    bot.results["1"] = dict(ok=True)
    bot.events.append(dict(player="p", name="FightRoom_State"))
    with pytest.raises(AssertionError, match="期限"):
        bot.wait("1", deadline=0)
    with pytest.raises(AssertionError, match="期限"):
        Player(bot, "p").take("FightRoom_State", deadline=0)
    assert bot.results and bot.events


def test_frames_require_contiguous_offsets_and_original_sequence():
    bot = Mock()
    p = Player(bot, "left")
    raw = (8).to_bytes(8, "big") + b"packet"
    cursor = dict(index=0, offset=9, generation=11)
    for offset in (9, 8):
        first, second = [dict(index=0, offset=o, raw=base64.b64encode(b), rawBytes=len(raw), sequence=8)
                         for o, b in [(0, raw[:9]), (offset, raw[9:])]]
        bot.request.side_effect = [dict(frames=[first], next=cursor), dict(frames=[second])]
        snapshot = dict(generation=11, frameCount=1)
        if offset == 9:
            assert p.frames(snapshot)[0]["raw"] == raw
            assert bot.request.call_args.kwargs["args"] == cursor
        else:
            with pytest.raises(AssertionError):
                p.frames(snapshot)


def test_redacted_frame_keeps_sequence_and_snapshot_boundary_without_raw_bytes():
    p = Player(Mock(), "owner")
    snapshot = dict(generation=11, frameCount=3, consumed=3, ack=3, overflow=False)
    hidden = dict(index=1, offset=0, sequence=2, redacted=True, rawBytes=90, commandHash=77)

    def packet(n):
        return dict(index=n-1, offset=0, sequence=n, rawBytes=8, raw=base64.b64encode(n.to_bytes(8, "big")))

    pages = [dict(frames=[packet(1), hidden], next=dict(generation=11, index=2)),
             dict(frames=[packet(3), packet(4)])]
    p.op = Mock(side_effect=pages)
    frames = p.frames(snapshot)
    assert [f["sequence"] for f in frames] == [1, 2, 3]
    assert frames[1] == hidden and "raw" not in frames[1]
    assert frames[2]["raw"] == (3).to_bytes(8, "big")
    p.op.side_effect = [snapshot, *pages]
    p.check_contiguous()
    p.op.side_effect = pages
    with pytest.raises(AssertionError, match="原始帧"):
        p.frames(snapshot, require_raw=True)


def test_metrics_missing_is_not_zero():
    with pytest.raises(ValueError):
        metrics("tx_msgq_sessions 0\n")


@pytest.mark.parametrize("wrong", ["enter", "state", "leave", "resend", "seq", "broadcast", None])
def test_fight_requires_same_room_and_frame_progress(wrong):
    p = Mock()
    p.bot.events = [dict(player=p.name, name="FightRoom_State", channel="lobby")] if wrong == "broadcast" else []
    # 第一份查询尚未看到单向操作，第二次查询才看到。实际发起的操作仍须只有两次。
    def snapshot(frame, actions, room=7):
        return dict(status="fighting", roomId=7, state=dict(roomId=room, frame=frame, actions=actions, ended=False))

    p.op.side_effect = [dict(requestSeq=4), snapshot(1, 0), snapshot(2, 1), dict(requestSeq=7),
                        snapshot(3, 2, 8 if wrong == "state" else 7)]
    p.obs.side_effect = [dict(generation=1, upAttempts=attempts, lastRequestSeq=seq)
                         for attempts, seq in [(3, 3), (4, 4), (6, 6),
                                               (8 if wrong == "resend" else 7, 8 if wrong == "seq" else 7)]]
    expires = 9999999999999
    p.call.side_effect = [dict(state=dict(roomId=7, stage="preparing")), dict(state=dict(roomId=7, battleEndsAt=expires)),
                          dict(roomId=8 if wrong == "enter" else 7, expiresAt=expires, actions=0, frame=1),
                          dict(roomId=8 if wrong == "leave" else 7)]
    if wrong:
        with pytest.raises(AssertionError):
            fight(p)
    else:
        assert fight(p)["second"]["actions"] == 2
    calls = [call.kwargs["command"] for call in p.op.call_args_list]
    assert calls.count("PVP_Act") == (0 if wrong == "enter" else 2)
    if not wrong:
        assert calls == ["PVP_Act", "FightRoom_Current", "FightRoom_Current", "PVP_Act", "FightRoom_Current"]


def test_player_process_demultiplexes_events_and_terminal_results(tmp_path):
    binary = tmp_path / "txbot"
    binary.write_text("""#!/usr/bin/env python3
import json, sys
submit = json.loads(input())
resume = json.loads(input())
print(json.dumps(dict(type="event", player="a", name="GlobalNotify")), flush=True)
for c in (resume, submit):
    print(json.dumps(dict(type="result", id=c["id"], ok=True, data=c["op"])), flush=True)
print(json.dumps(dict(type="result", id=json.loads(input())["id"], ok=True)), flush=True)
""")
    binary.chmod(0o700)
    ready = dict(nodes={"login-a": dict(service="login", httpUrl="http://unused")})
    with players((tmp_path, tmp_path), ready, tmp_path) as bot:
        pending = bot.send("player.submit", "a")
        assert bot.request("player.resume", player="a") == "player.resume"
        assert bot.wait(pending) == "player.submit"
        assert Player(bot, "a").take("GlobalNotify")["player"] == "a"


def test_consumption_rejects_gaps_even_when_final_ack_matches():
    p = Player(Mock(), "healthy")
    p.obs = Mock(return_value=dict(frameCount=3, consumed=3, ack=3))
    p.frames = Mock(return_value=[dict(sequence=i) for i in (1, 3, 3)])
    with pytest.raises(AssertionError):
        p.check_contiguous()


def test_restore_failure_requires_explicit_session_end():
    p = Player(Mock(), "expired")
    p.obs = Mock(return_value=dict(endedCount=0, restoreAttempts=1, readyCount=0))
    with pytest.raises(AssertionError):
        p.ended()

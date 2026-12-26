"""有限战斗验收的反例。"""
import unittest

import pytest
from copy import deepcopy
from unittest.mock import Mock, patch

from tools import player_checks as control


class BattleAcceptance(unittest.TestCase):
    def test_late_entry_confirms_each_batch_and_uses_buffered_live_frames(self):
        bot = Mock()
        stream = dict(roomId=70, timelineId="a", generation=3)

        def progress(executed, received):
            return dict(stream, executedFrame=executed, receivedFrame=received, recoveryFrame=65,
                        sealedFrame=max(65, received), inputReady=executed >= 64)

        def batch(first, last):
            return dict(ok=True, data=dict(stream, frames=[dict(number=n) for n in range(first, last + 1)]))

        bot.request.return_value = progress(0, 0)
        gap = dict(ok=False, error=dict(code="frame_gap"))
        bot.wait.side_effect = [
            gap, dict(ok=True, data=progress(0, 32)), batch(1, 32), dict(ok=True, data=progress(32, 32)),
            gap, dict(ok=True, data=progress(32, 64)), batch(33, 64), dict(ok=True, data=progress(64, 64)),
            # 已允许输入仍差第 65 帧。补到 65 后，缓冲中的实时帧 66 一并连续可读。
            gap, dict(ok=True, data=progress(64, 66)), batch(65, 66), dict(ok=True, data=progress(66, 66)),
        ]
        deadline = control.time.monotonic() + 15
        self.assertEqual(control.catch_up_entry(bot, "p1", 70, 47, deadline), progress(66, 66))
        calls = bot.send.call_args_list
        self.assertEqual([c.args[0] for c in calls].count("battle.catchup"), 3)
        self.assertEqual([c.kwargs["args"]["executedFrame"] for c in calls if c.args[0] == "battle.confirm"],
                         [32, 64, 66])
        self.assertTrue(all(c.kwargs["deadline"] == deadline for c in bot.wait.call_args_list))

    def test_entry_does_not_confirm_a_replaced_connection(self):
        bot = Mock()
        bot.request.return_value = dict(roomId=70, timelineId="a", generation=3, executedFrame=0,
                                        receivedFrame=1, recoveryFrame=1, sealedFrame=1)
        bot.wait.return_value = dict(ok=True, data=dict(roomId=70, timelineId="a", generation=4,
                                                       frames=[dict(number=1)]))
        with self.assertRaisesRegex(AssertionError, "代次"):
            control.catch_up_entry(bot, "p1", 70, 47, control.time.monotonic() + 15)
        self.assertEqual([c.args[0] for c in bot.send.call_args_list], ["battle.frames"])

    def test_recovery_commands_share_deadline_even_when_results_succeed(self):
        send = Mock(return_value="1")
        wait = Mock(return_value={"ok": True})
        with patch.object(control.time, "monotonic", side_effect=[1, 2, 3, 5, 6]):
            control.battle_step(send, wait, 5, "battle.status", "p1")
            with self.assertRaisesRegex(AssertionError, "已返回"):
                control.battle_step(send, wait, 5, "battle.catchup", "p1")
            with self.assertRaisesRegex(AssertionError, "待执行"):
                control.battle_step(send, wait, 5, "battle.confirm", "p1")
        self.assertEqual(send.call_count, 2)
        self.assertEqual([c.kwargs["deadline"] for c in wait.call_args_list], [5, 5])

    def test_exact_room_role_and_input(self):
        expected = {"targetFrame": 12, "inputSeq": 3, "moveX": 1, "moveY": 0, "commands": [{"commandID": 7, "code": 9}]}
        value = {"roomId": 70, "frames": [{"number": 11, "inputs": []}, {"number": 12, "inputs": [{"roleID": 47, **{k: v for k, v in expected.items() if k != "targetFrame"}}]}]}
        self.assertEqual(control.check_frames(value, 70, 47, 10, expected), (12, True))
        for kind in ("room", "role", "gap", "code", "missing"):
            with self.subTest(kind=kind):
                bad = deepcopy(value)
                if kind == "room": bad["roomId"] = 71
                if kind == "role": bad["frames"][1]["inputs"][0]["roleID"] = 48
                if kind == "gap": bad["frames"][0]["number"] = 10
                if kind == "code": bad["frames"][1]["inputs"][0]["commands"][0]["code"] = 8
                if kind == "missing": bad["frames"][1]["inputs"] = []
                with self.assertRaises(AssertionError):
                    control.check_frames(bad, 70, 47, 10, expected)
    def test_expiry_cannot_accept_changed_ttl_or_reused_room(self):
        room = {"roomId": 80, "battleEndsAt": 61000}
        control.check_expiry(room, 1000, 1010, 61050, [70, 71])
        for value, observed, old in [({"roomId":80,"battleEndsAt":6000},6050,[]), (room,81000,[]), (room,61050,[80])]:
            with self.subTest(room=value, observed=observed, old=old):
                with self.assertRaises(AssertionError):
                    control.check_expiry(value, 1000, 1010, observed, old)

    def test_automatic_start_uses_configured_duration_with_one_member(self):
        prepared = {"roomId": 90, "stage": "preparing", "createdAt": -1000, "prepareEndsAt": 1000,
                    "map": {"prepareSeconds": 2, "battleSeconds": 3}, "members": [{"roleID": 47}]}
        started = {**prepared, "stage": "fighting", "battleStartsAt": 1050, "battleEndsAt": 4050}
        control.check_automatic_start(prepared, started)
        control.check_expiry(started, 1050, 1050, 4100, [80], seconds=3)
        for changed in ({"battleStartsAt": 900, "battleEndsAt": 3900},
                        {"battleEndsAt": 61050}, {"roomId": 91}, {"members": []}):
            with self.subTest(changed=changed), self.assertRaises(AssertionError):
                control.check_automatic_start(prepared, {**started, **changed})

    def test_wait_for_current_cleanup_is_bounded_and_read_only(self):
        read = Mock(side_effect=[{"status": "unavailable"}, {"status": "none"}])
        with patch.object(control.time, "sleep"):
            control.wait_no_current(read)
        self.assertEqual(read.call_count, 2)
        with patch.object(control.time, "monotonic", side_effect=[0, 6]):
            with self.assertRaises(AssertionError):
                control.wait_no_current(lambda deadline: {"status": "unavailable"})

    def test_expected_failure_excludes_tool_and_progress_failures(self):
        control.check_failure({"ok":False,"error":{"code":"operation_failed"}})
        for code in ("deadline_exceeded","invalid_command","busy","frame_buffer","frame_progress"):
            with self.subTest(code=code), self.assertRaises(AssertionError):
                control.check_failure({"ok":False,"error":{"code":code}})

    def test_retired_resume_requires_failed_connection_attempt_and_unchanged_progress(self):
        before = dict(roomId=70, timelineId="a", generation=3, executedFrame=10, inputReady=True)
        after = dict(before, generation=4, inputReady=False)
        for code in ("operation_failed", "deadline_exceeded"):
            control.check_retired_resume(dict(ok=False, error=dict(code=code)), 70, before, after)
        for result in (dict(ok=True), dict(ok=False, error=dict(code="busy"))):
            with self.subTest(result=result), self.assertRaises(AssertionError):
                control.check_retired_resume(result, 70, before, after)
        timeout = dict(ok=False, error=dict(code="deadline_exceeded"))
        for change in (dict(generation=3), dict(generation=5), dict(roomId=71), dict(timelineId="b"),
                       dict(executedFrame=11), dict(inputReady=True)):
            with self.subTest(change=change), self.assertRaises(AssertionError):
                control.check_retired_resume(timeout, 70, before, dict(after, **change))

    def test_drain_rejection_still_requires_final_notification(self):
        seen = []
        rejected = {"ok": False, "error": {"code": "operation_failed"}}
        control.check_drain_failure(rejected, lambda: bool(seen), lambda deadline: seen.append("ended"), control.time.monotonic() + 1)
        self.assertEqual(seen, ["ended"])
        with self.assertRaises(AssertionError):
            control.check_drain_failure(rejected, lambda: False, lambda deadline: None, 0)
        with self.assertRaises(AssertionError):
            control.check_drain_failure({"ok": False, "error": {"code": "deadline_exceeded"}}, lambda: True, lambda deadline: None, 0)

    def test_late_success_cannot_pass_cleanup_or_drain_deadline(self):
        now = [0]
        def late_read(deadline):
            now[0] = 6
            return {"status": "none"}
        with self.subTest(kind="late"), patch.object(control.time, "monotonic", side_effect=lambda: now[0]):
            with self.assertRaises(AssertionError):
                control.wait_no_current(late_read)
        now[0] = 0
        seen = []
        def late_receive(deadline):
            now[0] = 6
            seen.append("ended")
        with self.subTest(kind="late"), patch.object(control.time, "monotonic", side_effect=lambda: now[0]):
            with self.assertRaises(AssertionError):
                control.check_drain_failure({"ok": False, "error": {"code": "operation_failed"}}, lambda: bool(seen), late_receive, 5)

    def test_automatic_start_rejects_wrong_preparation_deadline(self):
        prepared = {"roomId": 90, "stage": "preparing", "createdAt": 1000, "prepareEndsAt": 2000,
                    "map": {"prepareSeconds": 2, "battleSeconds": 3}, "members": [{"roleID": 47}]}
        started = {**prepared, "stage": "fighting", "battleStartsAt": 2050, "battleEndsAt": 5050}
        with self.assertRaises(AssertionError):
            control.check_automatic_start(prepared, started)


def test_pipelined_commands_keep_ids_and_interleaved_events():
    import io
    import json
    import time

    from conftest import Commands

    child = Mock(stdin=io.BytesIO())
    bot = Commands(child)
    first = bot.send("player.login", player="a")
    second = bot.send("player.login", player="b")
    stream = [{"type": "event", "player": "b"}, {"type": "result", "id": second, "ok": True, "data": 2},
              {"type": "result", "id": first, "ok": True, "data": 1}]
    with patch("conftest.read", side_effect=stream):
        assert bot.wait(first) == 1 and bot.wait(second) == 2
    assert bot.events == [stream[0]]
    assert [json.loads(line)["id"] for line in child.stdin.getvalue().splitlines()] == [first, second]
    with patch("conftest.read", return_value=stream[1]):
        with pytest.raises(AssertionError):
            bot.receive(time.monotonic() + 1)


def test_owner_reaps_client_that_ignores_eof_and_termination(tmp_path):
    import os
    import subprocess
    import sys

    from tools.check_environment import process

    original_wait = subprocess.Popen.wait

    def short_wait(child, timeout=None):
        return original_wait(child, timeout=.1 if timeout is not None else None)

    command = [sys.executable, "-c", "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
               "print('ready', flush=True); time.sleep(60)"]
    with patch.object(subprocess.Popen, "wait", short_wait), pytest.raises(subprocess.TimeoutExpired):
        with process(command, tmp_path, tmp_path / "client.log") as child:
            assert child.stdout.readline() == b"ready\n"
    with pytest.raises(ProcessLookupError):
        os.kill(child.pid, 0)

"""离线验证跨 Game 回写时间、发布结果和连续采集失败时的证据。"""
import time

import pytest

import test_combined_services as combined
from tools.fusion import check_game
from tools.fusion_monitor import matches, stopped_rows


@pytest.mark.parametrize("case", ["early", "partial", "crossing"])
def test_handoff_rejects_early_write_or_missing_baseline(monkeypatch, advance_time, case):
    baseline = [dict(level=0, items={})]
    expected = [dict(level=2, items={"1": 1})]
    observed = dict(schedule=dict(dueAtMs=10_000), mongoAtHandoff=baseline)
    monkeypatch.setattr(time, "time_ns", lambda: int(time.monotonic() * 1_000_000_000))

    def read(*args, **kwargs):
        if case == "crossing":
            # 到期前发起，返回时已经到期，不能充当到期前基线。
            advance_time(11)
        if case == "partial" and time.monotonic() < 10:
            return [dict(level=1, items={})]
        return expected

    monkeypatch.setattr(combined, "persisted_roles", read)
    reason = "缺少临近到期的 Mongo 基线" if case == "crossing" else "到期前 Mongo 已变化"
    with pytest.raises(AssertionError, match=reason):
        combined.wait_for_roles({}, expected, observed)


def test_handoff_samples_original_schedule_and_rechecks_crossing_read(monkeypatch, advance_time):
    baseline, expected = [dict(level=0)], [dict(level=2)]
    observed = dict(schedule=dict(dueAtMs=600_000), mongoAtHandoff=baseline)
    monkeypatch.setattr(time, "time_ns", lambda: int(time.monotonic() * 1_000_000_000))
    advance_time(47)  # 交接已消耗原排期的前 47 秒。
    starts = []

    def read(*args, **kwargs):
        starts.append(time.monotonic())
        if 599 <= starts[-1] < 600:
            advance_time(2)
        return baseline if time.monotonic() < 600 else expected

    monkeypatch.setattr(combined, "persisted_roles", read)
    combined.wait_for_roles({}, expected, observed)
    sample = observed["mongoBeforeDue"]
    assert sample["roles"] == baseline
    assert 590_000 <= sample["startedAtMs"] <= sample["readAtMs"] < 600_000
    assert starts[-2:] == [599, 601]
    assert observed["mongoReadStartedAtMs"] == observed["mongoReadAtMs"] == 601_000
    assert observed["mongoBeforeStop"] == expected


def test_combined_wait_keeps_its_deadline_without_a_save_schedule(monkeypatch, advance_time):
    def late_read(*args, **kwargs):
        advance_time(650)
        return [dict(level=1)]

    monkeypatch.setattr(combined, "persisted_roles", late_read)
    with pytest.raises(AssertionError):
        combined.wait_for_roles({}, [dict(level=1)], {})


def test_handoff_rejects_expired_publish():
    samples = dict(source_available=1, save_poll_last_success_timestamp_seconds=1, dirty_slots_completed_total=1,
                   save_publish_pending=0, save_publish_errors_total=0, save_publish_deferred_total=0,
                   save_publish_expired_total=1, save_inflight=0, save_missing_payload_total=0,
                   save_poll_errors_total=0, save_claimed_total=0)
    for name in ('save_settlements_total{result="error"}', 'save_settlements_total{result="retry"}',
                 'save_settlements_total{result="lease_lost"}', 'save_confirm_total{result="revision_changed"}',
                 'save_confirm_total{result="confirmed"}', 'save_settlements_total{result="complete"}'):
        samples[name] = 0
    with pytest.raises(AssertionError, match="save_publish_expired_total"):
        check_game(samples, 0)
    samples["save_publish_expired_total"] = 0
    check_game(samples, 0)


def test_zero_requires_fresh_complete_snapshot_and_confirmed_lease():
    now = time.time()
    queue = dict(up=1, save_queue_last_success_timestamp_seconds=now, save_queue_pending=0,
                 save_queue_overdue=0, save_queue_oldest_overdue_seconds=0)
    game = dict(up=1, source_available=1, save_claimed_total=1, save_inflight=0)
    rows = {"first-game": {"up": 0}, "second-game": game, "queue": queue}
    game["save_confirm_total.confirmed"] = 1
    assert not matches("settled", rows)
    game["save_settlements_total.complete"] = 1
    assert matches("settled", rows)
    queue["save_queue_last_success_timestamp_seconds"] = now - 121
    assert not matches("settled", rows)
    queue["save_queue_last_success_timestamp_seconds"] = now
    del queue["save_queue_pending"]
    assert not matches("settled", rows)


def test_lost_redis_requires_live_collector_and_both_game_targets_down():
    now = int(time.time())
    targets = {"a": "first-game", "b": "second-game", "save": "queue"}

    def series(instance, key, values):
        return dict(metric={"instance": instance, "__name__": key}, values=values)

    # 除最近的成功快照外，队列三项都应缺失。保留失败前最后一次成功的值。
    samples = [series("a", "up", [[now - 120, "0"]]), series("b", "up", [[now, "0"]]),
               series("save", "up", [[ts, "1"] for ts in range(now - 105, now + 1, 15)]),
               series("save", "tx_fusion_save_queue_last_success_timestamp_seconds",
                      [[ts, str(now - 110)] for ts in range(now - 105, now + 1, 15)])]
    for name in ("pending", "overdue", "oldest_overdue_seconds"):
        samples.append(series("save", "tx_fusion_save_queue_" + name, [[now - 105, "0"]]))
    rows = stopped_rows(samples, targets)
    assert not matches("redisStopped", rows)
    samples[0]["values"].append([now, "0"])
    rows = stopped_rows(samples, targets)
    assert matches("redisStopped", rows)
    assert not matches("redisStopped", {key: rows[key] for key in targets.values()})
    rows["queue"]["save_queue_overdue"] = 0
    assert not matches("redisStopped", rows)
    del rows["queue"]["save_queue_overdue"]
    rows["queue"]["up"] = 0
    assert not matches("redisStopped", rows)


@pytest.mark.parametrize("fault", ["first", "middle", "offline", "missing", "gap", "partial"])
def test_lost_redis_requires_unchanged_success_across_failed_polls(fault):
    queue = dict(up=1, save_queue_last_success_timestamp_seconds=100)
    healthy = dict(queue, save_queue_pending=0, save_queue_overdue=0, save_queue_oldest_overdue_seconds=0)
    rows = {"first-game": {"up": 0}, "second-game": {"up": 0}, "queue": queue,
            "queueHistory": [(100, healthy), (115, queue)]}
    assert not matches("redisStopped", rows)
    rows["queueHistory"].extend((ts, queue.copy()) for ts in range(130, 206, 15))
    assert matches("redisStopped", rows)
    history = rows["queueHistory"]
    if fault == "first":
        for _, sample in history[1:]:
            sample["save_queue_last_success_timestamp_seconds"] = 115
    elif fault == "middle":
        history[3][1]["save_queue_last_success_timestamp_seconds"] = 145
    elif fault == "offline":
        history[3][1]["up"] = 0
    elif fault == "missing":
        del history[3][1]["save_queue_last_success_timestamp_seconds"]
    elif fault == "gap":
        del history[3:5]
    else:
        history[3][1]["save_queue_pending"] = 0
    assert not matches("redisStopped", rows)

"""仅在本轮独占的 test 数据库中核对角色热记录和 Save 排期。"""
from binascii import crc_hqx
import json
import subprocess
import time
from urllib.request import urlopen

from tools.player import until


def slot(tag):
    return crc_hqx(tag.encode(), 0) % 16384


def game_metrics(node):
    with urlopen(node["metricsUrl"], timeout=3) as response:
        samples = dict(line.split() for line in response.read().decode().splitlines()
                       if line.startswith("tx_fusion_"))
    return {k.removeprefix("tx_fusion_"): float(v) for k, v in samples.items()}


def check_game(samples, complete):
    assert samples["source_available"] == 1 and samples["save_poll_last_success_timestamp_seconds"] > 0
    assert samples["dirty_slots_completed_total"] > 0
    for name in ("save_publish_pending", "save_publish_errors_total", "save_publish_deferred_total",
                 "save_publish_expired_total", "save_inflight", "save_missing_payload_total", "save_poll_errors_total",
                 'save_settlements_total{result="error"}', 'save_settlements_total{result="retry"}',
                 'save_settlements_total{result="lease_lost"}', 'save_confirm_total{result="revision_changed"}'):
        assert samples[name] == 0, (name, samples)
    for name in ("save_claimed_total", 'save_confirm_total{result="confirmed"}',
                 'save_settlements_total{result="complete"}'):
        assert samples[name] == complete, (name, samples)


class RoleSave:
    def __init__(self, ready, role):
        self.cli = ["docker", "exec", ready["redisContainer"], "redis-cli", "-n", str(ready["redisDB"])]
        self.role = role
        key = "role:{%d}" % role
        self.keys = [key, key + ":items", key + "@v"]

    def read(self, *args):
        return subprocess.check_output([*self.cli, "--raw", *args], text=True, timeout=5).strip()

    def record(self, level, items, clean=False):
        body, bag, rev = self.read("MGET", *self.keys).splitlines()
        main = json.loads(body)
        assert main["roleId"] == self.role and main["gDMainBattle"]["level"] == level, main
        assert "items" not in main and json.loads(bag)["items"] == items
        assert int(rev) > 0
        # 绝对过期时间不受三次取证间隔影响，清脏前后分别按 720h 和 24h 核对。
        expires = [int(self.read("PEXPIRETIME", key)) for key in self.keys]
        ttl = expires[0] - int(time.time() * 1000)
        expected = (24 if clean else 720) * 3600000
        assert len(set(expires)) == 1 and expected - 90000 < ttl <= expected, (expires, ttl)
        return dict(level=level, items=items, revision=rev, expiresAtMs=expires, ttlMs=ttl)

    def scheduled(self, started):
        # 仅在验收库中定位索引和桶。后台生产者与消费者不通过 SCAN 发现任务。
        self.index, = self.read("--scan", "--pattern", "txgame:task:dirty:v1:{*}").splitlines()
        assert slot(self.index.split("{")[1][:-1]) == slot(str(self.role))
        member, due = self.read("ZRANGE", self.index, "0", "-1", "WITHSCORES").splitlines()
        dirty = json.loads(member)
        assert dirty == {"type": "data.GDRole", "id": dict(kind="int64", value=str(self.role))}
        assert started <= int(due) - 600000 <= int(time.time() * 1000)
        # 发布是异步的。先等排期可见，再核对同一任务的原始到期时间。
        due_key, = until(lambda _: self.read("--scan", "--pattern", "txgame:task:*:{*}:due").splitlines(),
                         bool, interval=.2)
        self.base = due_key.removesuffix(":due")
        _, _, bucket, tag = self.base.split(":")
        assert 0 <= int(bucket) < 64 and slot(tag[1:-1]) == int(bucket) * 16384 // 64
        task, score = self.read("ZRANGE", due_key, "0", "-1", "WITHSCORES").splitlines()
        identity = f"int64:{self.role}"
        assert task == f"11:data.GDRole{len(identity)}:{identity}3:nil4:save", task
        payload = self.read("HGET", self.base + ":payload", task)
        assert score == payload == due
        return dict(index=self.index, dirty=dirty, bucket=self.base, task=task, dueAtMs=int(due), payload=payload)

    def settled(self, node):
        result = until(lambda _: game_metrics(node),
                       lambda s: s['save_settlements_total{result="complete"}'] > 0 and s["save_inflight"] == 0,
                       interval=.2)
        check_game(result, 1)
        # 独占库只有本角色的一条任务，结算后桶内六个键都应消失。
        keys = [self.base + ":" + suffix for suffix in ("due", "payload", "busy", "token", "attempts", "pending")]
        assert self.read("EXISTS", self.index, *keys) == "0"
        return result

"""通过定向 RPC、实体定位与独立 Redis 读取调度验收数据。"""
import json
import subprocess
import time

from tools.verify import verified_artifact

TARGETS = {"global": {"type": "global-game", "iD": 900000000001}, "1001": {"type": "server", "iD": 1001}}


class Sched:
    def __init__(self, inputs, ready, work):
        self.probe, _ = verified_artifact(inputs, "sched-probe")
        self.work = work
        self.config = work / "environment/program/assets/test/app.yml"
        self.redis = ["docker", "exec", ready["redisContainer"], "redis-cli", "-n", str(ready["redisDB"]), "--json"]
        self.instance_id = ready["nodes"]["sched"]["instanceId"]

    def call(self, op, payload, *, instance_id=None):
        args = [self.probe, "--config", self.config]
        if instance_id is not None:
            args += ["--instance-id", instance_id]
        value = json.loads(subprocess.check_output([*args, op], input=json.dumps(payload), text=True,
                                                   cwd=self.work, timeout=15))
        if op in ("owner", "confirmed", "binding", "replay"):
            return value
        assert value["schedInstanceID"] == self.instance_id
        return value["reply"]

    def hget(self, key, field):
        return json.loads(subprocess.check_output([*self.redis, "HGET", key, field], timeout=5))

    def count(self, target):
        return int(self.hget(f"txgame-test:rank:{{inspection-{target}}}:state", "count") or 0)

    def record(self, job_id):
        raw = self.hget("txgame-test:sched:{jobs}:jobs", job_id)
        return json.loads(raw) if raw is not None else None

    def wait_job(self, job_id, predicate):
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            record = self.record(job_id)
            if record is not None and predicate(record):
                return record
            time.sleep(.1)
        raise AssertionError(f"任务记录缺失或未就绪：{job_id} {record}")


def check_execution(record, target, revision, before, after):
    assert record["State"] == "done" and record["Active"] is None and record["LastError"] == ""
    assert record["Target"] == target and record["Revision"] == revision
    assert record["LastExecutionID"] and after == before + 1
    return record["LastExecutionID"]

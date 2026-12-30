"""代码声明发布与 Game 正常退出后，核对调度进度、绑定和业务幂等。"""
import json
import secrets
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from conftest import running_cluster
from tools.check_environment import check_replacement
from tools.sched import Sched, TARGETS, check_execution
from tools.verify import verified_artifact


@pytest.fixture
def release(request, inputs, monkeypatch):
    token = secrets.token_urlsafe(32)
    monkeypatch.setenv("TXE2E_SCHED_ADMIN_TOKEN", token)
    alternate, digest_b = verified_artifact(inputs, "program-b.tar.gz")
    _, digest_a = verified_artifact(inputs, "program.tar.gz")
    assert digest_a != digest_b
    with running_cluster(inputs, request, ("--alternate-archive", alternate, "--sched-admin")) as state:
        ctl, ready, evidence, work = state
        nodes = ready["nodes"]
        assert set(nodes) == {"game", "sched"}
        assert all(n["packageSHA256"] == digest_a for n in nodes.values())
        yield Sched(inputs, ready, work), ctl, nodes, evidence, digest_b, token


def now_ms():
    return time.time_ns() // 1_000_000


def check_retry(blocked, restored):
    assert blocked["State"] == "pending" and blocked["Attempts"] > 0 and blocked["LastError"]
    assert blocked["Active"]["ExecutionID"] and blocked["Active"]["ExecutionID"] == restored["LastExecutionID"]


def test_changed_retry_batch_fails():
    blocked = dict(State="pending", Attempts=1, LastError="offline", Active={"ExecutionID": "first"})
    with pytest.raises(AssertionError):
        check_retry(blocked, {"LastExecutionID": "second"})


@pytest.mark.parametrize("release", ["sched"], indirect=True)
def test_sched_release(release):
    sched, ctl, nodes, evidence, digest_b, token = release
    old_sched = sched.instance_id
    old_game = nodes["game"]["instanceId"]
    admin_url = nodes["sched"]["adminUrl"]

    def admin(path, body=None, *, authenticated=True):
        headers = {"Authorization": "Bearer " + token} if authenticated else {}
        req = Request(admin_url + "/api/" + path, headers=headers,
                      data=None if body is None else json.dumps(body).encode())
        with urlopen(req, timeout=5) as response:
            return json.load(response)

    def control(action, scope, ident, revision):
        return admin(action, dict(scope=scope, id=ident, expectedRevision=revision))["Revision"]

    def register(job_id, target="global", run_at=None, kind="rank.inspect"):
        job = dict(jobID=job_id, target=TARGETS[target], kind=kind)
        if run_at is not None:
            job["runAt"] = run_at
        return sched.call("register", {"job": job})

    initial = sched.call("list", {})
    fixed_ids = ("declared-a", "declared-b")
    assert sorted(j["job"]["jobID"] for j in initial["jobs"]) == list(fixed_ids)
    evidence["initial"] = initial
    with pytest.raises(HTTPError) as unauthorized:
        admin("jobs", authenticated=False)
    assert unauthorized.value.code == 401
    fixed_pause = control("pause", "job", "declared-a", 0)
    page = admin("jobs?limit=1")
    assert len(page["Jobs"]) == 1 and page["Jobs"][0]["Policy"]["Enabled"] and page["Next"]
    periodic_kind = "rank.inspect.periodic"
    kind_pause = control("pause", "kind", periodic_kind, 0)
    periodic = register("periodic", kind=periodic_kind)
    job_pause = control("pause", "job", "periodic", 0)

    run_at = now_ms() + 15_000
    recovery = register("recover", run_at=run_at)
    cancelled = register("cancelled", run_at=run_at)
    sched.call("cancel", {"jobID": "cancelled", "expectedRevision": cancelled["revision"]})
    assert ctl.request("stop", node="sched")["old"]["exitCode"] == 0
    confirmed = sched.call("confirmed", old_sched)
    binding = sched.call("binding", {})
    evidence["stoppedSched"] = dict(confirmed=confirmed, binding=binding)
    assert confirmed and binding == old_sched
    with pytest.raises(subprocess.CalledProcessError):
        sched.call("list", {}, instance_id=old_sched)
    stopped = evidence["stoppedJobs"] = {j: sched.record(j) for j in (*fixed_ids, "recover")}
    assert stopped["recover"]["State"] == "pending"
    before = sched.count("global")
    deadline = max(run_at, *(stopped[j]["NextRunAt"] for j in fixed_ids))
    # 停服必须跨过动态和旧声明的执行时刻；分钟 cron 的下一次触发应在一分钟内。
    assert deadline <= now_ms() + 60_000
    time.sleep(max(0, (deadline - now_ms() + 100) / 1000))
    replacement = ctl.request("start", node="sched", version="b")["new"]
    assert replacement["packageSHA256"] == digest_b
    check_replacement(nodes["sched"], replacement)
    admin_url = replacement["adminUrl"]
    sched.instance_id = replacement["instanceId"]

    # 新进程先独立补执行，首次管理 Actor 调用在 Redis 观察到完成后才发出。
    recovered = sched.wait_job("recover", lambda r: r["State"] == "done")
    check_execution(recovered, TARGETS["global"], recovery["revision"], before, sched.count("global"))
    evidence["recovered"] = {j: sched.record(j) for j in (*fixed_ids, "cancelled", "recover")}
    records = evidence["recovered"]
    assert records["cancelled"]["State"] == "cancelled"
    assert records["declared-a"]["NextRunAt"] != stopped["declared-a"]["NextRunAt"]
    assert not records["declared-b"]["PolicyEnabled"]
    for j in fixed_ids:
        assert records[j]["LastExecutionID"] == stopped[j]["LastExecutionID"]
    sched.call("list", {})
    assert sched.call("binding", {}) == sched.instance_id
    controls = admin("controls?job=declared-a&job=periodic")
    pauses = {(c["Scope"], c["ID"]) for c in controls if c["Paused"]}
    assert {("job", "declared-a"), ("kind", periodic_kind), ("job", "periodic")} <= pauses
    fixed_resumed = control("resume", "job", "declared-a", fixed_pause)
    kind_resumed = control("resume", "kind", periodic_kind, kind_pause)
    jobs = sched.call("list", {"kind": periodic_kind})["jobs"]
    assert len(jobs) == 1 and jobs[0]["blockers"] == ["job paused"]
    control("resume", "job", "periodic", job_pause)
    control("pause", "job", "declared-a", fixed_resumed)
    control("pause", "kind", periodic_kind, kind_resumed)
    assert register("periodic", kind=periodic_kind)["revision"] == periodic["revision"]
    assert register("cancelled", run_at=run_at)["state"] == "cancelled"
    after = register("after-handoff", run_at=now_ms() + 3_600_000)
    assert sched.call("cancel", {"jobID": "after-handoff", "expectedRevision": after["revision"]})["state"] == "cancelled"

    baseline = evidence["countsBeforeGameStop"] = {name: sched.count(name) for name in TARGETS}

    def phase(label):
        return {name: register(label + "-" + name, name, now_ms()) for name in TARGETS}

    def completed(created, increment, owner):
        result = {}
        for name, job in created.items():
            record = sched.wait_job(job["job"]["jobID"], lambda r: r["State"] == "done")
            check_execution(record, TARGETS[name], job["revision"], baseline[name] + increment - 1, sched.count(name))
            assert sched.call("owner", TARGETS[name]) == owner
            result[name] = record
        return result

    previous = evidence["beforeGameStop"] = completed(phase("before-game-handoff"), 1, old_game)
    assert ctl.request("stop", node="game")["old"]["exitCode"] == 0
    assert sched.call("confirmed", old_game)
    pending = phase("during-game-handoff")
    blocked = evidence["blocked"] = {}
    for name, job in pending.items():
        blocked[name] = sched.wait_job(job["job"]["jobID"], lambda r: r["State"] == "pending" and
                                       r["Active"] and r["Attempts"] > 0 and r["LastError"])
        assert sched.count(name) == baseline[name] + 1

    replacement_game = ctl.request("start", node="game", version="b")["new"]
    new_game = replacement_game["instanceId"]
    assert replacement_game["packageSHA256"] == digest_b
    check_replacement(nodes["game"], replacement_game)
    evidence["owners"] = dict(sched=[old_sched, sched.instance_id], game=[old_game, new_game])
    restored = evidence["restored"] = completed(pending, 2, new_game)
    replayed = evidence["replayed"] = {}
    for name, target in TARGETS.items():
        check_retry(blocked[name], restored[name])
        old = previous[name]
        run = dict(jobID=old["JobID"], revision=old["Revision"], executionID=old["LastExecutionID"],
                   kind=old["Kind"], scheduledAt=old["RunAt"], timeZone=old["TimeZone"])
        replayed[name] = sched.call("replay", dict(target=target, run=run))
        assert replayed[name]["gameInstanceID"] == new_game and replayed[name]["reply"]["skipped"]
        assert sched.count(name) == baseline[name] + 2
    evidence["afterGameHandoff"] = completed(phase("after-game-handoff"), 3, new_game)
    assert sched.call("binding", {}) == sched.instance_id
    evidence["finalCounts"] = {name: sched.count(name) for name in TARGETS}
    for name in ("sched", "game"):
        assert ctl.request("stop", node=name)["old"]["exitCode"] == 0

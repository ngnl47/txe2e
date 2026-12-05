"""普通包有限 Sched 的 RPC、定位与 Redis 业务计数交叉验收。"""
import time

import pytest

from tools.sched import Sched, TARGETS, check_execution


def test_incomplete_execution_fails():
    target = {"type": "server", "iD": 1001}
    record = dict(State="done", Target=target, Revision=1, Active=None, LastError="", LastExecutionID="batch")
    for change in [dict(LastExecutionID=""), dict(Target={}), dict(Active={}), dict(LastError="failed")]:
        with pytest.raises(AssertionError):
            check_execution(record | change, target, 1, 4, 5)
    with pytest.raises(AssertionError):
        check_execution(record, target, 1, 4, 6)


@pytest.mark.parametrize("cluster", ["sched"], indirect=True)
def test_finite_sched(cluster, inputs):
    ctl, ready, evidence, work = cluster
    sched = Sched(inputs, ready, work)
    nodes = ready["nodes"]
    assert set(nodes) == {"game", "sched"}
    registered = [r for r in ready["dueMembers"] if r["kind"] == "node"]
    assert sorted(r["alias"] for r in registered) == ["game", "sched"]
    for r in registered:
        node = nodes[r["alias"]]
        assert r["state"] == "work" and node["registeredServices"] == [r["alias"]]
        assert r["id"] == node["nid"] and r["endpoint"] == node["dueEndpoint"]
    evidence["nodes"] = {name: n["nid"] for name, n in nodes.items()}
    fixed = "rank-inspect/global"
    pause = sched.call("pause", {"scope": "job", "iD": fixed})
    assert pause["paused"] and pause["iD"] == fixed
    sched.wait_job(fixed, lambda r: r["Active"] is None)
    tasks = evidence["tasks"] = {}
    for name, target in TARGETS.items():
        tasks[name] = dict(key=f"txgame-test:rank:{{inspection-{name}}}:state", before=sched.count(name),
                           request=dict(jobID="finite-" + name, kind="rank.inspect", target=target,
                                        runAt=time.time_ns() // 1000000))
    for task in tasks.values():
        task["created"] = sched.call("register", {"job": task["request"]})
    for name, task in tasks.items():
        record = sched.wait_job(task["request"]["jobID"], lambda r: r["State"] == "done")
        task["after"] = sched.count(name)
        task["execution"] = check_execution(record, TARGETS[name], task["created"]["revision"],
                                            task["before"], task["after"])
        task["owner"] = sched.call("owner", TARGETS[name])
        assert task["owner"] == nodes["game"]["nid"]
    for task in tasks.values():
        duplicate = task["duplicate"] = sched.call("register", {"job": task["request"]})
        assert duplicate["revision"] == task["created"]["revision"] and duplicate["state"] == "done"
        assert duplicate["lastExecutionID"] == task["execution"]
    for name, task in tasks.items():
        final = task["final"] = sched.record(task["request"]["jobID"])
        task["finalCount"] = sched.count(name)
        assert check_execution(final, TARGETS[name], task["created"]["revision"],
                               task["before"], task["finalCount"]) == task["execution"]
    for name in ("sched", "game"):
        assert ctl.request("stop", node=name)["old"]["exitCode"] == 0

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


def check_sched_members(nodes, registered):
    assert set(nodes) == {"game", "sched"}
    assert sorted(r["services"] for r in registered) == [["game"], ["sched"]]
    for r in registered:
        name, = r["services"]
        node = nodes[name]
        assert r["status"] == "running" and r["state"] == "work" and r.get("entityHost") is True
        assert r["services"] == node["registeredServices"]
        assert r["id"] == node["instanceId"] and r["processID"] == node["processId"]
        assert r["endpoint"] and r["endpoint"] == node["endpoint"]
        if name == "game":
            assert r["kind"] == "node" and r["alias"] == name and r["oneway"]
        else:
            assert not r.get("kind") and not r.get("alias") and not r.get("oneway")


def test_sched_registration_requires_host_but_not_oneway():
    nodes = {name: dict(instanceId=name + "-id", processId=name + "-process", registeredServices=[name],
                        endpoint=name + ":9100") for name in ("game", "sched")}
    game, sched = [dict(id=n["instanceId"], processID=n["processId"], services=n["registeredServices"],
                        status="running", state="work", entityHost=True, endpoint=n["endpoint"]) for n in nodes.values()]
    game.update(kind="node", alias="game", oneway="oneway://game:9200")
    check_sched_members(nodes, [sched, game])
    for change in (dict(entityHost=False), dict(state="hang"), dict(processID="retired"),
                   dict(endpoint=""), dict(oneway="oneway://sched:9200"), dict(kind="node", alias="sched")):
        with pytest.raises(AssertionError):
            check_sched_members(nodes, [game, dict(sched, **change)])


@pytest.mark.parametrize("cluster", ["sched"], indirect=True)
def test_finite_sched(cluster, inputs):
    ctl, ready, evidence, work = cluster
    nodes = ready["nodes"]
    check_sched_members(nodes, ready["members"])
    sched = Sched(inputs, ready, work)
    evidence["nodes"] = {name: n["instanceId"] for name, n in nodes.items()}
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
        assert task["owner"] == nodes["game"]["instanceId"]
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

"""用同一普通程序包验证配置发布、逐台重启和回滚后的领奖结果。"""
import hashlib
import json
import shutil
from tools.check_environment import log_events
from tools.player import Player, claim as claim_reward

import pytest
from conftest import players, running_cluster


@pytest.mark.parametrize("field,value", [
    ("accountID", 11), ("roleID", 22), ("before", {}), ("rewardID", 1),
    ("after", {"1": 1}), ("after", {"1": 1, "2": 2}),
])
def test_rejects_broken_claim(field, value):
    previous = dict(accountID=1, roleID=2, after={"1": 1})
    result = dict(accountID=1, roleID=2, before={"1": 1}, after={"1": 1, "2": 1}, rewardID=2)
    check_claim(previous, result, 2)
    with pytest.raises(AssertionError):
        check_claim(previous, dict(result, **{field: value}), 2)


def check_claim(previous, result, reward):
    assert result["accountID"] > 0 and result["roleID"] > 0
    if previous:
        for key in ("accountID", "roleID"):
            assert result[key] == previous[key]
    before = previous["after"] if previous else {}
    item = str(reward)
    assert result["before"] == before and result["rewardID"] == reward
    assert result["after"] == {**before, item: before.get(item, 0) + 1}


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


@pytest.fixture
def rollout_environment(inputs, request):
    bundle, root = inputs
    entries = json.loads((root / "manifest.json").read_text())["artifacts"]
    for name in ("config-a.tar.gz", "config-b.tar.gz"):
        assert entries[name]["path"] == name and entries[name]["sha256"] == digest(bundle / name)
    snapshots = {}
    for label in ("a", "b"):
        entry = entries[f"config-{label}.tar.gz"]
        assert entry["sourceArchiveSHA256"] == entries["program.tar.gz"]["sha256"]
        snapshots[label] = {k: entry[k] for k in ("sha256", "version", "sourceArchiveSHA256")}
    assert snapshots["a"]["version"] != snapshots["b"]["version"]
    with running_cluster(inputs, request, ("--config-snapshot", bundle / "config-a.tar.gz")) as state:
        _, ready, observed, work = state
        assert ready["configSnapshot"] == snapshots["a"]
        server = work / "environment/program/server"
        binary = digest(server)
        observed.update(initialSnapshot=ready["configSnapshot"], binarySHA256Before=binary)
        with players(inputs, ready, work) as bot:
            yield (*state, snapshots, bot)
        observed["binarySHA256After"] = digest(server)
        assert observed["binarySHA256After"] == binary
    package = json.loads((work / "environment/environment.json").read_text())["package"]
    assert package["binarySHA256"] == binary and package["archiveSHA256"] == entries["program.tar.gz"]["sha256"]


@pytest.mark.parametrize("rollout_environment", [("config-rollout", "--actor-logs")], indirect=True)
def test_config_rollout(rollout_environment, inputs):
    ctl, ready, observed, work, snapshots, bot = rollout_environment
    bundle, _ = inputs
    nodes = dict(ready["nodes"])
    assert set(nodes) == {"game-a", "game-b", "gate", "login"}
    games = ("game-a", "game-b")
    credential = "debug:config-" + ready["runId"]
    stages = observed["stages"] = []
    changes = observed["changes"] = []
    previous = {}

    def members():
        rows = ctl.request("members")["members"]
        assert sorted(r["id"] for r in rows) == sorted(n["instanceId"] for n in nodes.values())
        assert all(r["status"] == "running" for r in rows)
        return rows

    def stop(name):
        old = ctl.request("stop", node=name)["old"]
        changes.append(dict(stopped=old))
        expected = nodes.pop(name)
        assert old["instanceId"] == expected["instanceId"] and old["exitCode"] == 0
        return old

    def claim(phase, reward):
        nonlocal previous
        stage = dict(phase=phase, members=members())
        stages.append(stage)
        p = Player(bot, phase)
        p.enter(credential, role=previous.get("roleID"))
        before, reply = claim_reward(p)
        # 归并数量前先核对跨进程恢复的道具身份。领奖后的完整背包由 claim_reward 核对。
        assert all(str(v["itemId"]) == k for k, v in before.items())
        result = stage["result"] = dict(accountID=p.access["accountId"], roleID=p.role, sessionID=p.sid,
                                         before={k: v["quantity"] for k, v in before.items()},
                                         after={k: v["quantity"] for k, v in reply["items"].items()},
                                         rewardID=reply["reward"]["itemId"])
        # 每次启动都有独立日志，只在当前存活的 Game 中查找该角色的驻留实例。
        marker = f"actor activation kind=role uid={p.role} state=ready"
        owners = [n for n in games if n in nodes and marker in (work / "environment" / nodes[n]["log"]).read_text()]
        assert len(owners) == 1, owners
        stage["gameOwner"] = nodes[owners[0]]["instanceId"]
        p.op("logout")
        p.op("release")
        check_claim(previous, result, reward)
        previous = result
        return owners[0]

    # 首次停实际承载该角色的 Game，随后每次领奖只留下一个可选 Game。
    first = observed["initialOwner"] = claim("initial-a", 1)
    second, = (name for name in games if name != first)
    for label, old_reward, new_reward in (("b", 1, 2), ("a", 2, 1)):
        path = bundle / f"config-{label}.tar.gz"
        installed = ctl.request("publish", snapshot=str(path))["configSnapshot"]
        changes.append(dict(published=installed))
        assert installed == snapshots[label]
        claim(f"published-{label}-before-restart", old_reward)
        for name, phase, reward in ((first, "old-survivor", old_reward), (second, "new-survivor", new_reward)):
            old = stop(name)
            claim(f"{label}-{phase}", reward)
            new = ctl.request("start", node=name)["new"]
            nodes[name] = new
            assert new["instanceId"] != old["instanceId"] and new["nid"] != old["nid"]
            assert old["endpoint"] == new["endpoint"]
            changes.append(dict(started=new, members=members()))

    rejected = observed["rejectedCandidates"] = {}
    baseline = {r["id"]: r["endpoint"] for r in members()}
    for fault in ("missing-file", "wrong-schema"):
        directory = work / fault
        shutil.copytree(work / "environment/program/config/current", directory)
        if fault == "missing-file":
            (directory / "beijing/item_tbbase.json").unlink()
            reason = "item_tbbase.json: no such file"
        else:
            path = directory / "beijing/manifest.json"
            manifest = json.loads(path.read_bytes())
            manifest["schemaVersion"] = "incompatible-test-schema"
            path.write_text(json.dumps(manifest))
            reason = "config schema version mismatch: data=incompatible-test-schema"
        candidate = rejected[fault] = ctl.request("candidate", config=str(directory))["candidate"]
        log = (work / "environment" / candidate["log"]).read_text()
        assert candidate["exitCode"] > 0 and reason in log
        assert not log_events(log, "server started successfully")
        assert candidate["endpoint"] not in baseline.values()
        assert {r["id"]: r["endpoint"] for r in members()} == baseline
        claim(fault + "-old-service", 1)

    for name in ("login", "gate", first, second):
        stop(name)
    observed["finalMembers"] = members()

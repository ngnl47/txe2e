"""用同一普通程序包验证配置发布、逐台重启和回滚后的领奖结果。"""
import hashlib
import json
import os
import shutil
import subprocess

import pytest
from conftest import running_cluster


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
    for name in ("config-a.tar.gz", "config-b.tar.gz", "bag-player.mjs"):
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
        yield (*state, snapshots)
        observed["binarySHA256After"] = digest(server)
        assert observed["binarySHA256After"] == binary
    package = json.loads((work / "environment/environment.json").read_text())["package"]
    assert package["binarySHA256"] == binary and package["archiveSHA256"] == entries["program.tar.gz"]["sha256"]


@pytest.mark.parametrize("rollout_environment", [("config-rollout", "--actor-logs")], indirect=True)
def test_config_rollout(rollout_environment, inputs):
    ctl, ready, observed, work, snapshots = rollout_environment
    bundle, _ = inputs
    nodes = dict(ready["nodes"])
    assert set(nodes) == {"game-a", "game-b", "gate", "login"}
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
        scenario = dict(credential=credential, rewardID=reward, before=previous.get("after", {}))
        if previous:
            scenario["roleID"] = previous["roleID"]
        path = work / f"{phase}-input.json"
        path.write_text(json.dumps(scenario))
        stage = dict(phase=phase, members=members())
        stages.append(stage)
        env = dict(os.environ, TXCLIENT_BAG_SCENARIO=str(path), TXCLIENT_LOGIN_URL=nodes["login"]["httpUrl"])
        with (work / f"{phase}.json").open("w") as out, (work / f"{phase}.log").open("w") as log:
            proc = subprocess.run(["node", bundle / "bag-player.mjs"], cwd=work, env=env,
                                  stdout=out, stderr=log, timeout=45)
        stage["exitCode"] = proc.returncode
        proc.check_returncode()
        result = stage["result"] = json.loads((work / f"{phase}.json").read_text())
        check_claim(previous, result, reward)
        previous = result

    claim("initial-a", 1)
    # 首次停实际承载该角色的 Game，随后每次领奖只留下一个可选 Game。
    marker = f"actor activation kind=role uid={previous['roleID']} state=ready"
    games = ("game-a", "game-b")
    owners = [n for n in games if marker in (work / "environment" / nodes[n]["log"]).read_text()]
    assert len(owners) == 1, owners
    first = observed["initialOwner"] = owners[0]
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
        assert '"message":"server started successfully"' not in log
        assert candidate["endpoint"] not in baseline.values()
        assert {r["id"]: r["endpoint"] for r in members()} == baseline
        claim(fault + "-old-service", 1)

    for name in ("login", "gate", first, second):
        stop(name)
    observed["finalMembers"] = members()

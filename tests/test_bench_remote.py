"""跨机编排离线契约。仅使用临时文件、短命令和替身，不连接宿主。"""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import threading
import time
from unittest.mock import Mock, patch

import pytest

from bench import remote, worker
from tools.prepare import digest


def inventory():
    hosts = [dict(id=role, role=role, ssh="user@" + role, privateIP=f"10.0.0.{index}", procs=4)
             for index, role in enumerate(("bot", "gate", "game", "deps"), 1)]
    hosts[0]["shards"] = ["a", "b"]
    return dict(hosts=hosts, identityFile="/key")


def test_inventory_requires_each_shard_on_one_generator():
    inv = inventory()
    assert remote.shard_names(inv) == ["a", "b"]
    inv["hosts"].append(dict(inv["hosts"][0], id="bot-2"))
    with pytest.raises(ValueError):
        remote.shard_names(inv)
    inv["hosts"][-1]["shards"] = []
    with pytest.raises(ValueError):
        remote.shard_names(inv)
    inv["hosts"][-1].update(role="game", shards=["d"])
    with pytest.raises(ValueError):
        remote.shard_names(inv)


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    path = tmp_path / "bundle"
    path.mkdir()
    (path / "txbench").write_bytes(b"txbench")
    (path / "manifest.json").write_text("{}")
    stats = dict(ClientSHA256=digest(path / "txbench"), ServerSHA256=digest(path / "manifest.json"))
    monkeypatch.setattr(remote, "verify", lambda *args: stats)

    def stage(command, check):
        assert command[:2] == [path / "clusterctl", "bench-stage"]
        root = Path(command[command.index("--output") + 1])
        root.mkdir()
        (root / "server").write_text("{}")
        (root / "bench_probe.py").write_text("")
        inv = json.loads(Path(command[command.index("--inventory") + 1]).read_bytes())
        for host in inv["hosts"]:
            directory = root / "hosts" / host["id"]
            directory.mkdir(parents=True)
            (directory / "config.tar.gz").write_bytes(b"host")
            spec = dict(role=host["role"], commands=[], remoteDirectory="/tmp/example/" + host["id"])
            if host["role"] == "gate":
                spec.update(LoginURL="http://10.0.0.2:9999", wsUrl="ws://10.0.0.2:9000",
                            commands=[dict(id="gate"), dict(id="login")])
            elif host["role"] != "bot":
                spec["commands"] = [dict(id=host["role"])]
            (directory / "spec-template.json").write_text(json.dumps(spec))

    monkeypatch.setattr(remote.subprocess, "run", stage)
    return path


def test_prepare_is_offline_and_pins_inputs(bundle, tmp_path):
    out = tmp_path / "out"
    manifest = remote.prepare(inventory(), bundle, out, 21, 30, 180, 20, run_id="round")
    assert manifest["Build"]["Scenario"] == "txbench-pong-v1"
    assert manifest["LoginURL"] == "http://10.0.0.2:9999"
    assert [s["Count"] for s in manifest["Shards"]] == [11, 10]
    assert "Start" not in manifest
    bot = json.loads((out / "hosts/bot/spec-template.json").read_bytes())
    assert [x["id"] for x in bot["commands"]] == ["a", "b"]
    assert all("--evidence-barrier" in x["argv"] for x in bot["commands"])
    with tarfile.open(out / "package.tar.gz") as package:
        assert {"worker.py", "txbench", "server", "bench_probe.py"} <= set(package.getnames())
        assert not any(name.startswith("hosts") for name in package.getnames())
    (out / "hosts/game/config.tar.gz").write_bytes(b"wrong")
    with patch.object(remote, "ssh") as ssh:
        with pytest.raises(ValueError, match="摘要"):
            remote.run(out)
        ssh.assert_not_called()


def test_single_run_and_failure_evidence(bundle, tmp_path):
    out = tmp_path / "out"
    remote.prepare(inventory(), bundle, out, 21, 30, 180, run_id="round")
    with patch.object(remote, "ssh", side_effect=RuntimeError("未上传")) as ssh:
        result = remote.run(out)
        assert result["status"] == "failed"
        assert (result["plannedUp"], result["plannedDown"]) == (12600, 31500)
        assert "clientPassed" not in result
        assert any("未上传" in e for e in result["problems"])
        assert json.loads((out / "evidence.json").read_bytes()) == result
        ssh.reset_mock()
        with pytest.raises(FileExistsError):
            remote.run(out)
        ssh.assert_not_called()


def test_control_preserves_ssh_error_without_retry(tmp_path):
    log = tmp_path / "control.jsonl"
    failure = subprocess.CalledProcessError(255, ["ssh"], stderr="Connection reset by peer")
    with patch.object(remote.subprocess, "run", side_effect=failure) as run:
        with pytest.raises(RuntimeError, match="Connection reset by peer"):
            remote.control({"identityFile": "key", "_controlLog": str(log)},
                           {"id": "bot-b", "ssh": "user@host"}, "/tmp/close.json", {})
        assert run.call_count == 1
    row = json.loads(log.read_bytes())
    assert row["status"] == "failed"
    assert "255" in row["error"] and "Connection reset by peer" in row["error"]


def test_changed_package_and_wrong_identity(tmp_path):
    (tmp_path / "server").write_text("changed")
    with pytest.raises(ValueError):
        worker.verify(tmp_path, {"server": "0" * 64})
    with pytest.raises(ValueError):
        worker.verify_build({"txbench": "a", "server": "b"},
                            {"ClientSHA256": "a", "ServerSHA256": "different"})


def worker_spec(root, commands, seconds=5, role="bot"):
    (root / "package.json").write_text('{"files": {}}')
    end = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    return dict(role=role, deadline=end.isoformat(), graceSeconds=.1,
                commands=[dict(id=str(i), argv=[sys.executable, "-c", code])
                          for i, code in enumerate(commands)])


def test_worker_uses_only_declared_observability(tmp_path, monkeypatch):
    monkeypatch.setenv("TX_METRICS_LISTEN", "127.0.0.1:19200")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "http://localhost:4318/v1/traces")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "example=local")
    code = """import os
print(os.getenv('TX_METRICS_LISTEN'))
print(any(k.startswith('OTEL_') for k in os.environ))
"""
    spec = worker_spec(tmp_path, [code, code])
    spec["commands"][0]["env"] = {"TX_METRICS_LISTEN": "127.0.0.1:9300"}
    result = worker.supervise(tmp_path, spec, collect=False)
    assert result["status"] == "passed"
    assert (tmp_path / "0.log").read_text().splitlines() == ["127.0.0.1:9300", "False"]
    assert (tmp_path / "1.log").read_text().splitlines() == ["None", "False"]


@pytest.mark.parametrize("commands,seconds,passed,forced", [
    (["pass", "import time;time.sleep(.3)"], 3, True, False),
    (["raise SystemExit(7)"], 3, False, False),
    (["import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(60)"], .6, False, True),
])
def test_worker_exits_and_deadline(tmp_path, commands, seconds, passed, forced):
    result = worker.supervise(tmp_path, worker_spec(tmp_path, commands, seconds), collect=False)
    assert (result["status"] == "passed") == passed
    assert all(p["exitCode"] is not None for p in result["processes"])
    assert bool(result["forcedPIDs"]) == forced
    assert json.loads((tmp_path / "host-result.json").read_bytes()) == result


@pytest.mark.parametrize("role,controlled,cleanup,passed", [
    ("deps", True, 0, True), ("game", True, None, False), ("deps", False, 0, False),
    ("deps", True, None, False), ("deps", True, 1, False),
])
def test_compose_controlled_stop_preserves_observed_code(tmp_path, role, controlled, cleanup, passed):
    script = "import signal,time;from pathlib import Path;signal.signal(signal.SIGTERM,lambda *_:exit(130));"
    script += "\nwhile not Path('service-ready.json').exists(): time.sleep(.01)\n"
    script += "Path('stop').touch();time.sleep(5)" if controlled else "exit(130)"
    spec = worker_spec(tmp_path, [script], role=role)
    spec["graceSeconds"] = 2
    if cleanup is not None:
        spec["cleanup"] = ["cleanup"]
    with patch.object(worker, "command", return_value={"exitCode": cleanup}), patch.object(worker, "service_ready", return_value=True):
        result = worker.supervise(tmp_path, spec, collect=False)
    assert (result["status"] == "passed") == passed
    assert result["processes"][0]["exitCode"] == 130
    if cleanup is not None:
        assert result["dependencyCleanup"]["exitCode"] == cleanup


@pytest.mark.parametrize("event", ["stop", "signal", "unready", "exited"])
def test_supervisor_requires_ready_live_service_and_controlled_stop(tmp_path, event):
    spec = worker_spec(tmp_path, ["pass"], role="game")
    child = Mock(pid=123, returncode=0)
    child.poll.return_value = None

    def finish(_):
        if event == "signal":
            # 直接调用已安装的处理器，不向 pytest 进程发信号。
            worker.signal.getsignal(worker.signal.SIGTERM)(worker.signal.SIGTERM, None)
        else:
            if event == "exited":
                child.poll.return_value = 0
            (tmp_path / "stop").touch()

    with (patch.object(worker.subprocess, "Popen", return_value=child),
          patch.object(worker, "stop_all", return_value=[]),
          patch.object(worker, "service_ready", return_value=event != "unready"),
          patch.object(worker.time, "sleep", side_effect=finish)):
        result = worker.supervise(tmp_path, spec, collect=False)
    assert (result["status"] == "passed") == (event == "stop")
    assert result["processes"][0]["exitCode"] == 0


def test_hosts_finish_at_different_times(monkeypatch):
    monkeypatch.setattr(remote.time, "sleep", lambda _: None)
    completion = iter([None, {"status": "passed"}])
    rows = remote.wait_files([{"id": "a"}, {"id": "b"}], "host-result.json", time.monotonic()+4,
                             lambda h, _: {"status": "passed"} if h["id"] == "a" else next(completion))
    assert len(rows) == 2


def test_remote_wait_rejects_late_files_and_transport_failure(tmp_path):
    clock = [1]
    def late(*_):
        clock[0] = 10
        return {"ready": True}
    with patch.object(remote.time, "monotonic", side_effect=lambda: clock[0]):
        with pytest.raises(TimeoutError):
            remote.wait_files([{"id": "a"}], "service-ready.json", 10, late)
    with patch.object(remote, "ssh", side_effect=local_ssh):
        assert remote.read_remote({}, {}, str(tmp_path / "missing")) is None
    failed = subprocess.CalledProcessError(255, ["ssh"], stderr="connection lost")
    with patch.object(remote.subprocess, "run", side_effect=failed):
        with pytest.raises(RuntimeError, match="connection lost"):
            remote.read_remote({"identityFile": "key"}, {"id": "a", "ssh": "host"}, "ready.json")


@pytest.mark.parametrize("valid", [True, False])
def test_verified_cache_or_upload(tmp_path, valid):
    archive = tmp_path / "package.tar.gz"
    archive.write_bytes(b"package")
    result = subprocess.CompletedProcess([], 0, (digest(archive) if valid else "bad") + " file")
    with patch.object(remote, "ssh", return_value=result) as ssh, patch.object(remote, "copy") as copy:
        remote.upload_package({}, {}, archive, "/tmp/run/package.tar.gz", digest(archive))
        assert copy.call_count == int(not valid)
        if valid:
            assert ssh.call_args.args[2][0] == "cp"


def test_background_launch_releases_control_pipe(tmp_path):
    (tmp_path / "worker.py").write_text("import time; time.sleep(1)")
    subprocess.run(["sh", "-c", remote.launch_script(str(tmp_path))], capture_output=True, timeout=.5, check=True)


def local_ssh(inv, host, argv):
    return subprocess.run(argv, capture_output=True, text=True, check=True, timeout=10)


def test_atomic_publish_and_snapshot_wait_use_one_ssh_without_scp(tmp_path):
    request, result = tmp_path / "capture.json", tmp_path / "final.json"
    value = {"phase": "final", "literal": "引号' $(false) `false`"}

    def consume():
        deadline = time.monotonic() + 2
        while not request.exists() and time.monotonic() < deadline:
            time.sleep(.005)
        worker.write(result, json.loads(request.read_bytes()))

    thread = threading.Thread(target=consume)
    thread.start()
    with patch.object(remote, "ssh", side_effect=local_ssh) as ssh, patch.object(remote, "copy") as copied:
        row = remote.control({}, {"id": "gate"}, request, value, result)
    thread.join(2)
    assert row == value and ssh.call_count == 1
    copied.assert_not_called()
    assert not request.with_suffix(".tmp").exists()


def test_missing_snapshot_fails_and_permission_is_not_fabricated(tmp_path):
    with patch.object(remote, "ssh", side_effect=local_ssh):
        with pytest.raises(subprocess.CalledProcessError):
            remote.control({}, {"id": "gate"}, tmp_path / "capture.json", {"phase": "final"}, tmp_path / "missing.json")
    assert not (tmp_path / "missing.json").exists()


@pytest.mark.parametrize("already_done", [True, False])
def test_remote_stop_reuses_result_or_waits_for_worker_in_one_ssh(tmp_path, already_done):
    result = {"status": "passed", "processes": [{"exitCode": 0}]}
    if already_done:
        worker.write(tmp_path / "host-result.json", result)

    def respond():
        end = time.monotonic() + 2
        while not (tmp_path / "stop").exists() and time.monotonic() < end:
            time.sleep(.005)
        worker.write(tmp_path / "host-result.json", result)

    with patch.object(remote, "ssh", side_effect=local_ssh) as ssh:
        if not already_done:
            thread = threading.Thread(target=respond)
            thread.start()
        assert remote.stop_host({}, {}, str(tmp_path)) == result
        if not already_done:
            thread.join(2)
        assert ssh.call_count == 1
        assert (tmp_path / "stop").exists() != already_done


def test_long_drain_uses_remaining_deadline_and_propagates_timeout():
    with (patch.object(remote.time, "monotonic", return_value=100),
          patch.object(remote, "ssh", return_value=Mock(stdout="")),
          patch.object(remote, "wait_files", side_effect=TimeoutError("排水未结束")) as wait):
        with pytest.raises(TimeoutError):
            remote.stop_host({}, {}, "/tmp/test")
        assert wait.call_args.args[2] == 160


def specs_for(hosts):
    return {h["id"]: dict(remoteDirectory="/tmp/" + h["id"], commands=[dict(id=h["role"])]) for h in hosts}


def exited(role):
    row = dict(status="passed", processes=[dict(id=role, exitCode=0)], stopRequested=role != "bot")
    if role == "deps":
        row["dependencyCleanup"] = dict(exitCode=0)
        row["processes"][0]["exitCode"] = 130
    return row


def test_completed_bots_are_reused_and_phase_order_is_preserved():
    hosts = [{"id": r, "role": r} for r in ["bot", "gate", "game", "deps"]]
    done = exited("bot")
    evidence = {"hosts": {"bot": done}, "problems": []}
    with patch.object(remote, "stop_host", side_effect=lambda _, h, d: exited(h["role"])) as stop:
        remote.stop_hosts({}, hosts, specs_for(hosts), evidence)
    assert [x.args[1]["id"] for x in stop.call_args_list] == ["gate", "game", "deps"]
    assert evidence["hosts"]["bot"] is done
    assert not evidence["problems"]


def test_same_phase_is_parallel_and_one_failure_does_not_skip_peers():
    barrier = threading.Barrier(2)
    events = []
    hosts = [dict(id=role, role=role) for role in ["game", "deps"]]
    hosts.extend([dict(id="a", role="gate"), dict(id="b", role="gate")])
    evidence = {"hosts": {}, "problems": []}

    def stop(inv, host, directory):
        if host["role"] == "gate":
            barrier.wait(timeout=1)
            events.append(host["id"])
            if host["id"] == "a":
                raise TimeoutError("SSH退出确认超时")
        else:
            assert set(events) == {"a", "b"}
            events.append(host["id"])
        return exited(host["role"])

    with patch.object(remote, "stop_host", side_effect=stop):
        remote.stop_hosts({}, hosts, specs_for(hosts), evidence)
    assert set(evidence["hosts"]) == {"b", "game"}
    assert "deps" not in events
    assert any("a: SSH退出确认超时" in p for p in evidence["problems"])
    assert any("依赖保留" in p for p in evidence["problems"])


def test_failed_but_confirmed_exit_keeps_failure_and_releases_dependencies():
    hosts = [{"id": r, "role": r} for r in ["game", "deps"]]
    evidence = {"hosts": {}, "problems": []}
    failed = dict(exited("game"), status="failed", forcedPIDs=[1], processes=[dict(id="game", exitCode=-9)])
    with patch.object(remote, "stop_host", side_effect=[failed, exited("deps")]):
        remote.stop_hosts({}, hosts, specs_for(hosts), evidence)
    assert evidence["problems"] == ["game 未正常结束"]
    assert "deps" in evidence["hosts"]


def test_missing_login_exit_cannot_release_dependencies():
    hosts = [dict(id=r, role=r) for r in ("gate", "deps")]
    specs = specs_for(hosts)
    specs["gate"]["commands"].append(dict(id="login"))
    evidence = {"hosts": {}, "problems": []}
    with patch.object(remote, "stop_host", return_value=exited("gate")) as stop:
        remote.stop_hosts({}, hosts, specs, evidence)
    assert stop.call_count == 1 and "deps" not in evidence["hosts"]
    assert any("退出" in issue for issue in evidence["problems"])


def test_login_waits_for_all_gate_endpoints_and_cancellation(monkeypatch):
    item = {"waitEndpoints": [dict(service="gate", endpoint=host + ":9200", websocket=host + ":9000")
                              for host in ("a", "b")]}
    process = Mock()
    process.poll.return_value = None
    monkeypatch.setattr(worker.time, "sleep", lambda _: None)
    with patch.object(worker, "service_ready", side_effect=[False, True]) as ready:
        worker.wait_command_dependencies({"role": "gate"}, item, [process], time.monotonic()+10, lambda: False)
        assert ready.call_count == 2
        assert ready.call_args.args[0]["endpoints"] == item["waitEndpoints"]
    with patch.object(worker, "service_ready") as ready:
        with pytest.raises(RuntimeError):
            worker.wait_command_dependencies({"role": "gate"}, item, [process], time.monotonic()+10, lambda: True)
        ready.assert_not_called()
    with pytest.raises(TimeoutError):
        worker.wait_command_dependencies({"role": "gate"}, item, [process], time.monotonic()-1, lambda: False)


@pytest.mark.parametrize("failure,expected_hosts", [
    ("", ["bot"]), ("exit", ["bot"]), ("download", ["bot-2"]), ("copy", ["bot-2"]), ("ssh", ["bot", "bot-2"]),
    ("cleanup", ["bot"]), ("forced", ["bot"]), ("wrong-exit", ["bot"]), ("bad-process", ["bot"]),
])
def test_remote_same_build_summary_after_host_failure(bundle, tmp_path, monkeypatch, failure, expected_hosts):
    out = tmp_path / "out"
    inv = inventory()
    bot = inv["hosts"][0]
    bot["shards"] = ["a"]
    inv["hosts"].append(dict(bot, id="bot-2", ssh="user@bot-2", privateIP="10.0.0.5", shards=["b"]))
    plan = remote.prepare(inv, bundle, out, 20, 30, 180, run_id="round")
    uploaded = {}
    launches, summaries = [], []
    missing = failure in ("download", "bad-process")
    exit_b = 7 if failure == "exit" else 0
    passed = not missing and exit_b == 0

    def copy(inv, host, local, target, download=False):
        if host["id"] == "bot" and ((failure == "download" and download) or
                                    (failure == "copy" and local.name.endswith(".observed.json"))):
            raise subprocess.CalledProcessError(1, ["scp"])
        if download:
            with tarfile.open(local, "w:gz") as archive:
                for sid in host.get("shards", []):
                    raw = tmp_path / (sid + ".result.json")
                    shard = next(s for s in plan["Shards"] if s["ID"] == sid)
                    raw.write_text(json.dumps(dict(Shard=shard, ManifestSHA256="c"*64, ExitCode=0,
                                                   Traffic=dict(OnlineAtPermit=10))))
                    archive.add(raw, arcname=raw.name)
        else:
            uploaded[target] = local

    def ssh(inv, host, argv, check=True):
        if argv[0] == "sha256sum":
            if argv[1] not in uploaded:
                return subprocess.CompletedProcess([], 1, "")
            return subprocess.CompletedProcess([], 0, digest(uploaded[argv[1]]))
        if argv[0] == "sh" and "nohup" in argv[2]:
            launches.append(host["id"])
        if argv[1] == "summarize":
            summaries.append(host["id"])
            if failure == "ssh" and host["id"] == "bot":
                return subprocess.CompletedProcess([], 255, "", "connection lost")
            dest = "/tmp/example/" + host["id"]
            assert argv[:4] == [dest + "/txbench", "summarize", "--manifest", dest + "/run.json"]
            manifest = json.loads(uploaded[argv[3]].read_bytes())
            assert manifest["Start"] and manifest["Shards"] == plan["Shards"]
            assert [Path(path).name for path in argv[4:]] == (
                ["b.observed.json"] if missing else ["a.observed.json", "b.observed.json"])
            assert [json.loads(uploaded[name].read_bytes())["ExitCode"] for name in argv[4:]] == (
                [0] if missing else [0, exit_b])
            up, down = (6000, 15000) if missing else (12000, 30000)
            summary = dict(RunID=plan["RunID"], ClientPassed=passed, LoadSatisfied=not missing,
                           PlannedUp=12000, PlannedDown=30000, UnknownUp=12000-up, CompletedUp=up, NetworkStarted=up,
                           Gates={"ws://10.0.0.2:9000": 10 if missing else 20},
                           Shards=[dict(ID=sid, Success=6000, Down=15000) for sid in ("b" if missing else "ab")],
                           ExpectedDown=down, CompletedDown=down)
            return subprocess.CompletedProcess([], int(not passed), json.dumps(summary), "")

    def wait(group, filename, deadline, read):
        if filename == "service-ready.json":
            return [dict(ready=True)]
        if filename != "host-result.json":
            sid, = group[0]["shards"]
            return [dict(RunID="round", ManifestSHA256="c"*64, ShardID=sid, Sessions=10, AckSubmitted=True,
                         Sent=6000, Completed=6000, ExpectedDown=15000, ReceivedDown=15000,
                         ReceivedByGate={"ws://10.0.0.2:9000": 15000}, Pending=0, Invalid=0)]
        first = dict(exitCode=0) if failure == "bad-process" else dict(id="a", exitCode=0)
        return [dict(status="passed", processes=[first]),
                dict(status="failed" if exit_b else "passed", processes=[dict(id="b", exitCode=exit_b)])]

    def control(inv, host, path, value, result=None):
        if result:
            from test_bench import metrics
            return dict(text=metrics(sessions=20, published=100 if value["phase"] == "baseline" else 30100))

    def stop(inv, host, directory):
        row = exited(host["role"])
        if host["role"] == "gate":
            row["processes"].append(dict(id="login", exitCode=1 if failure == "wrong-exit" else 0))
            if failure == "forced":
                row["forcedPIDs"] = [1234]
        if host["role"] == "deps" and failure == "cleanup":
            row["dependencyCleanup"]["exitCode"] = 1
        return row

    monkeypatch.setattr(remote, "ssh", ssh)
    monkeypatch.setattr(remote, "copy", copy)
    monkeypatch.setattr(remote, "wait_files", wait)
    monkeypatch.setattr(remote, "control", control)
    monkeypatch.setattr(remote, "stop_host", stop)
    result = remote.run(out)
    assert result["status"] == ("failed" if failure else "passed"), result["problems"]
    assert launches == ["deps", "game", "gate", "bot", "bot-2"]
    assert result["summaryExitCode"] == int(not passed)
    assert result["clientPassed"] == passed
    assert summaries == expected_hosts and result["summaryHost"] == expected_hosts[-1]
    assert json.loads((out / "hosts/bot-2/evidence/b.result.json").read_bytes())["ExitCode"] == 0
    if missing:
        summary = json.loads((out / "summary.json").read_bytes())
        assert summary["PlannedUp"] == 12000 and summary["CompletedUp"] == summary["UnknownUp"] == 6000
        assert not result["loadSatisfied"] and any("a 缺片" in p for p in result["problems"])
    elif failure in ("copy", "ssh"):
        # 即使备用主机汇总达标，也要保留这次传输失败，本轮不能转为通过。
        assert len(result["problems"]) == 1 and "汇总传输失败 bot" in result["problems"][0]
    else:
        assert result["loadSatisfied"]

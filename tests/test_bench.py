"""分片、屏障与制品的离线契约。替身不连接服务，不启动真实发生器。"""
from hashlib import sha256
import json
import subprocess
import sys
import tarfile
import time

import pytest

from bench import coordinator as c
from bench.artifacts import verify
from bench.local import stop_all


def plan(target="managed"):
    return c.make_manifest(target, "round", "http://localhost:9102", 1001, 6, 10, 50, ["a", "b"],
                           dict(ClientSHA256="c"*64, ServerSHA256="s"*64 if target == "managed" else ""))


def metrics(sessions=3, published=10, pending=0, errors=0, reclaimed=0):
    return f"""tx_msgq_mailbox_source_available 1
tx_msgq_replay_budget_source_available 1
tx_msgq_sessions {sessions}
tx_msgq_replay_budget_bytes {pending}
tx_msgq_downlink_published_total{{kind="session"}} {published}
tx_msgq_downlink_publish_errors_total{{kind="session"}} {errors}
tx_msgq_replay_reclaimed_sessions_total {reclaimed}
"""


def test_external_only_needs_client_and_diagnostic_is_strict(tmp_path):
    entries = {}
    def save(name, project):
        entries[name] = dict(path=name, project=project, sha256=sha256((tmp_path/name).read_bytes()).hexdigest())
        c.write(tmp_path/"manifest.json", dict(platform="linux/amd64", artifacts=entries))
    (tmp_path/"txbench").write_bytes(b"client")
    save("txbench", "txbot")
    assert verify(tmp_path, "external", "linux/amd64")["ServerSHA256"] == ""
    with pytest.raises(ValueError):
        verify(tmp_path, "managed", "linux/amd64")
    (tmp_path/"clusterctl").write_bytes(b"tool")
    save("clusterctl", "txgame")
    (tmp_path/"server").write_bytes(b"server")
    digest = sha256(b"server").hexdigest()
    name = "program-bench.tar.gz"
    for diagnostics, binary in [(False, digest), (True, "bad"), (True, digest)]:
        c.write(tmp_path/"package.json", dict(environment="test", diagnostics=diagnostics, binarySHA256=binary))
        with tarfile.open(tmp_path/name, "w:gz") as tar:
            for part in ("server", "package.json"):
                tar.add(tmp_path/part, arcname="program/"+part)
        save(name, "txgame")
        if diagnostics and binary == digest:
            assert verify(tmp_path, "managed", "linux/amd64")["ServerSHA256"] == digest
        else:
            with pytest.raises(ValueError):
                verify(tmp_path, "managed", "linux/amd64")
    (tmp_path/"txbench").write_bytes(b"other")
    with pytest.raises(ValueError):
        verify(tmp_path, "external", "linux/amd64")


def test_barrier_checks_each_gate_before_permitting_close():
    actions, evidence = [], c.new_evidence("managed", "round", 6, 10, 50)
    gates = {"g1": {"wsUrl": "ws://g1"}, "g2": {"wsUrl": "ws://g2"}}
    def wait(sid, filename, deadline):
        actions.append(filename)
        return dict(RunID="round", ManifestSHA256="a"*64, ShardID=sid, Sessions=3, AckSubmitted=True,
                    ReceivedByGate={"ws://g1": 3, "ws://g2": 2} if sid == "a" else {"ws://g1": 2, "ws://g2": 3},
                    Sent=2, Completed=2, ExpectedDown=5, ReceivedDown=5, Invalid=0, Pending=0)
    def capture(gid, phase):
        actions.append((gid, phase))
        if phase == "baseline":
            return metrics()
        return metrics(published=15, pending=int(gid == "g1" and phase == "final-0"))

    c.coordinate(plan(), evidence, time.monotonic()+5, wait, lambda _: actions.append("release"),
                 gates, capture, lambda sid, _: actions.append("close-"+sid))
    assert actions == ["a.ready.json", "b.ready.json", ("g1", "baseline"), ("g2", "baseline"), "release",
                       "a.result.json.settled.json", "b.result.json.settled.json",
                       ("g1", "final-0"), ("g2", "final-0"), ("g1", "final-1"), ("g2", "final-1"),
                       "close-a", "close-b"]
    assert evidence["serverEvidence"]["publishedByGate"] == {"ws://g1": 5, "ws://g2": 5}
    with pytest.raises(ValueError):
        c.coordinate(plan(), c.new_evidence("managed", "round", 6, 10, 50), time.monotonic()+5, wait, lambda _: pytest.fail("未就绪不能放行"),
                     gates, lambda g, _: metrics(sessions=2 if g == "g1" else 4), None)
    for first in (9, 10):
        with pytest.raises(ValueError):
            c.coordinate(plan(), c.new_evidence("managed", "round", 6, 10, 50), time.monotonic()+5, wait, lambda _: None, gates,
                         lambda g, phase: metrics(published=10 if phase == "baseline" else (first if g == "g1" else 30-first)),
                         lambda *_: pytest.fail("一端少发不能由另一端抵消"))


@pytest.mark.parametrize("broken", ["broken", '{"Shard":{"ID":"b","First":3,"Count":3}}'])
def test_broken_shard_does_not_hide_healthy_result_or_process_failure(tmp_path, broken):
    a, b = tmp_path/"a", tmp_path/"b"
    a.write_text(broken)
    shard = plan()["Shards"][1]
    c.write(b, dict(Shard=shard, ExitCode=0))
    def execute(files):
        path, = files
        assert json.loads(path.read_text()) == {"Shard": shard, "ExitCode": -9}
        return subprocess.CompletedProcess([], 1, json.dumps(dict(RunID="round", ClientPassed=False, LoadSatisfied=False,
                                            PlannedUp=1200, PlannedDown=3000)), "")
    evidence = c.new_evidence("managed", "round", 6, 10, 50)
    c.summarize(tmp_path, plan(), evidence, {"a": (a, 0), "b": (b, -9)}, execute)
    assert evidence["status"] == "failed" and evidence["problems"]
    assert (tmp_path/"summary.json").exists() and a.read_text() == broken
    assert json.loads(b.read_text())["ExitCode"] == 0


def test_normal_and_forced_exit():
    normal = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    stubborn = subprocess.Popen([sys.executable, "-c",
        'import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); print("ready",flush=True); time.sleep(60)'],
        stdout=subprocess.PIPE, text=True)
    try:
        assert stubborn.stdout.readline().strip() == "ready"
        assert stop_all([normal, stubborn], grace=.15) == [stubborn.pid]
        assert normal.returncode != 0 and stubborn.returncode != 0
    finally:
        for child in (normal, stubborn):
            if child.poll() is None:
                child.kill()
            child.wait()
        stubborn.stdout.close()


@pytest.mark.parametrize("publishing", [False, True])
def test_empty_mailbox_requires_live_sources(publishing):
    text = metrics(sessions=0, published=0)
    sample = c.metrics(text, publishing=publishing)
    assert sample["sessions"] == sample["charged"] == 0
    for source in ("mailbox", "replay_budget"):
        name = f"tx_msgq_{source}_source_available"
        for replacement in ("", f"{name} 0", f"{name} 2", f"{name} 1\n{name} 1"):
            with pytest.raises(ValueError):
                c.metrics(text.replace(f"{name} 1", replacement), publishing=publishing)


def test_closed_counts_and_strict_metrics():
    row = dict(AckSubmitted=True, Sent=2, Completed=2, ExpectedDown=5, ReceivedDown=5, Invalid=0, Pending=0)
    assert c.closed_counts([row]) == 5
    for bad in [[], [dict(row, Completed=1)], [dict(row, ReceivedDown=4)], [dict(row, AckSubmitted=False)]]:
        with pytest.raises(ValueError):
            c.closed_counts(bad)
    for text in ["", metrics().replace("tx_msgq_replay_budget_bytes 0", ""),
                 metrics().replace("sessions 3", "sessions NaN"), metrics() + metrics(),
                 metrics(errors=1), metrics(reclaimed=1), metrics(sessions=0)]:
        with pytest.raises(ValueError):
            c.gate_snapshot(["g"], lambda *_: text, "baseline", 3)


def test_cli_rejects_multiple_logins_and_cross_mode_options():
    from bench.run import parse
    common = ["--sessions", "10", "--duration", "30s"]
    login = ["--login", "http://127.0.0.1:9102"]
    for flags in [[], login*2, login+["--topology", "t"], login+["--inventory", "i"],
                  login+["--gate", "ws://example"], login+["--expect-gate", "ws://example"]]:
        with pytest.raises(SystemExit):
            parse([*common, "--target", "external", *flags])
    with pytest.raises(SystemExit):
        parse([*common, "--target", "managed", *login])


@pytest.mark.parametrize("issue", ["identity", "late", "settled"])
def test_failed_barrier_never_issues_late_release_or_close(issue):
    def wait(sid, filename, deadline):
        stale = issue == "settled" and "settled" in filename or issue == "identity" and sid == "b"
        return dict(RunID="old" if stale else "round", ShardID=sid, ManifestSHA256="a"*64, Sessions=3)
    released = []
    with pytest.raises((ValueError, TimeoutError)):
        c.coordinate(plan(), c.new_evidence("managed", "round", 6, 10, 50), time.monotonic() + (-1 if issue == "late" else 5),
                     wait, released.append, {"a": {"wsUrl": "ws://a"}, "b": {"wsUrl": "ws://b"}}, lambda *_: metrics(),
                     lambda *_: pytest.fail("未取得裁剪证据不能发关闭许可"))
    assert bool(released) == (issue == "settled")


@pytest.mark.parametrize("target,fault", [("external", ""), ("external", "short"),
                                          ("managed", ""), ("managed", "cleanup"), ("managed", "claims"),
                                          ("managed", "offline"), ("managed", "wrong-gate"), ("managed", "wrong-plan"),
                                          ("managed", "missing-exit"), ("managed", "sampling")])
def test_local_entry_uses_only_selected_resources(tmp_path, monkeypatch, target, fault, request):
    """用文件替身走正式 CLI 的两种路径，不建立 TCP、SSH 或 Docker 连接。"""
    from contextlib import contextmanager
    from types import SimpleNamespace
    from bench import local, run

    trace = []
    work = tmp_path / "run"
    client = tmp_path / "txbench"
    client.write_text("fake")
    c.write(tmp_path / "manifest.json", {})
    monkeypatch.setattr(local, "verify", lambda *_: plan(target)["Build"])
    monkeypatch.setattr(run.remote, "run", lambda *_: pytest.fail("本机不能操作 SSH"))
    login = "http://127.0.0.1:9102"
    gate = "http://127.0.0.1:9199/metrics"
    nodes = {"game": dict(service="game", pid=11), "gate": dict(service="gate", pid=12, metricsUrl=gate, wsUrl="ws://g"),
             "login": dict(service="login", pid=13, httpUrl=login)}
    if fault == "sampling":
        from bench import observation
        request.getfixturevalue("advance_time")

        @contextmanager
        def listen(_):
            trace.append("listen")
            yield 4318
            trace.append("drained")

        def unavailable(*_):
            raise TimeoutError("采集超时")

        nodes["game"]["metricsUrl"] = "http://127.0.0.1:9500/metrics"
        monkeypatch.setattr(observation.Traces, "listen", listen)
        monkeypatch.setattr(observation, "read_url", unavailable)

    @contextmanager
    def environment(args, root, log):
        assert target == "managed" and root == work and args[1] == "up"
        assert args[args.index("--bench-profile") + 1] == "pong"
        if fault == "sampling":
            assert args[-5:] == ["--game-metrics", "--bench-observation", "C", "--otlp-port", "4318"]
        else:
            assert "--bench-observation" not in args and "--game-metrics" not in args
        trace.append("up")
        yield SimpleNamespace(returncode=0)
        (work/"environment").mkdir()
        exits = [dict(node=name, pid=node["pid"], exitCode=0) for name, node in nodes.items()
                 if not (fault == "missing-exit" and name == "gate")]
        c.write(work/"environment/environment.json", dict(status="stopped", runId="owner", nodes=exits,
                containers={name: dict(stopped=fault != "cleanup") for name in ("redis", "mongo", "etcd", "nats")}))

    monkeypatch.setattr(local, "process", environment)
    monkeypatch.setattr(local, "read", lambda *_: dict(type="ready", runId="owner", nodes=nodes))
    monkeypatch.setattr(local, "command", lambda child, op: trace.append(op))

    def capture(url, timeout):
        from io import BytesIO
        assert target == "managed" and url == gate
        trace.append("metrics")
        return BytesIO(metrics(sessions=1, published=30 if (work/"release.json").exists() else 10).encode())
    monkeypatch.setattr(local, "urlopen", capture)

    def start(cmd, cwd, **kwargs):
        assert cmd[0] == client and cmd[1] == "run" and cwd == work
        assert ("--evidence-barrier" in cmd) == (target == "managed")
        p = json.loads((work/"run.json").read_text())
        assert p["Target"] == target and p["LoginURL"] == login and "GateURL" not in p
        trace.append("client")
        sid = cmd[cmd.index("--shard")+1]
        row = dict(RunID=p["RunID"], ManifestSHA256=("d" if fault == "wrong-plan" else "c")*64, ShardID=sid)
        c.write(work/(sid+".ready.json"), dict(row, Sessions=1))
        if target == "managed":
            c.write(work/(sid+".result.json.settled.json"), dict(row, AckSubmitted=True, Sent=20,
                    Completed=20, ExpectedDown=20, ReceivedDown=20, ReceivedByGate={"ws://g": 20}, Pending=0, Invalid=0))
        c.write(work/(sid+".result.json"), dict(Shard=p["Shards"][0], ManifestSHA256="c"*64, ExitCode=1,
                                                Traffic={"OnlineAtPermit": int(fault != "offline")}))
        done = work/("release.json" if target == "external" else sid+".result.json.close.json")
        return SimpleNamespace(pid=1, poll=lambda: 0 if done.exists() else None, wait=lambda: 0, returncode=0)

    def execute(argv, cwd, **kwargs):
        assert argv[0] == client and argv[1] == "summarize" and cwd == work
        assert json.loads(argv[-1].read_text())["ExitCode"] == 0
        trace.append("summary")
        summary = dict(RunID=json.loads((work/"run.json").read_text())["RunID"], ClientPassed=True,
                       PlannedUp=20, PlannedDown=20, Gates={"ws://other" if fault == "wrong-gate" else "ws://g": 1},
                       Shards=[dict(ID="client-0", Success=20, Down=20)],
                       LoadSatisfied=fault != "short", NetworkStarted=20, ExpectedDown=20,
                       CompletedUp=20, CompletedDown=19 if fault == "claims" else 20)
        return subprocess.CompletedProcess(argv, 0, json.dumps(summary), "")
    monkeypatch.setattr(local.subprocess, "Popen", start)
    monkeypatch.setattr(local.subprocess, "run", execute)
    argv = ["--target", target, "--bundle", str(tmp_path), "--output", str(work),
            "--sessions", "1", "--duration", "1s"]
    if target == "external":
        argv += ["--login", login]
    if fault == "sampling":
        argv += ["--observation", "C"]
    assert run.main(argv) == int(bool(fault))
    result = json.loads((work/"evidence.json").read_text())
    assert result["clientPassed"] and result["loadSatisfied"] == (fault != "short")
    if target == "external":
        assert trace == ["client", "summary"] and result["serverEvidence"]["status"] == "not-collected"
    elif fault == "sampling":
        assert trace == ["listen", "up", "client", "metrics", "metrics", "summary", "stop", "drained"]
        assert result["status"] == result["serverEvidence"]["status"] == "passed"
        report = json.loads((work/"observation.json").read_text())
        assert report["status"] == "unavailable" and "costs" not in report
        assert any("采集超时" in p for p in report["problems"])
    else:
        assert trace == ["up", "client", "metrics", "metrics", "summary", "stop"]
        assert (result["serverEvidence"]["status"] == "passed") == (fault in ("", "cleanup", "missing-exit"))


def test_settlement_cannot_move_completions_between_shards():
    proof = dict(settled=[dict(ShardID="a", Sent=2, ReceivedDown=5), dict(ShardID="b", Sent=2, ReceivedDown=5)],
                 published=10, gateSessions={"ws://g": 2})
    summary = dict(NetworkStarted=4, CompletedUp=4, ExpectedDown=10, CompletedDown=10, Gates={"ws://g": 2},
                   Shards=[dict(ID="a", Success=1, Down=3), dict(ID="b", Success=3, Down=7)])
    assert c.verify_settlement(proof, summary)

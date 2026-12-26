"""M6-A 仅使用离线数据和本机回环接收端，不启动服务或发生器。"""
import json
import time
from datetime import datetime, timezone

import pytest

from bench.run import parse


def test_observation_only_for_local_managed():
    common = ["--sessions", "100", "--duration", "120s", "--observation", "C"]
    assert parse([*common, "--target", "managed"]).observation == "C"
    for args in (["--target", "external", "--login", "http://localhost:9102"],
                 ["--target", "managed", "--inventory", "hosts"]):
        with pytest.raises(SystemExit):
            parse([*common, *args])


def test_windows_are_relative_to_start():
    from bench.observation import schedule
    assert list(schedule("A", 120)) == [("before", -0.5), ("after", 120)]
    for group in "BC":
        assert list(schedule(group, 120))[1:-1] == [(f"scrape-{i}", 7.5 + i * 15) for i in range(8)]


def packet(start, name, parent=b"", trace_id=b"x"*16):
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
    request = ExportTraceServiceRequest()
    resource = request.resource_spans.add()
    resource.resource.attributes.add(key="service.name").value.string_value = "txgame-game"
    resource.scope_spans.add().spans.add(name=name, start_time_unix_nano=start, trace_id=trace_id,
                                         span_id=b"c"*8 if parent else b"r"*8, parent_span_id=parent)
    return request.SerializeToString()


def test_trace_joins_split_batches_and_excludes_warmup():
    from bench.trace_receiver import Traces
    traces = Traces()
    traces.games = {"txgame-game"}
    traces.accept(packet(99, "Gate System_Ping", trace_id=b"w"*16))
    with pytest.raises(ValueError, match="父子"):
        traces.result("C", 100, 200, 100)
    traces.accept(packet(201, "Role.Ping", b"r"*8))
    traces.accept(packet(100, "Gate System_Ping"))
    got = traces.result("C", 100, 200, 100)
    assert (got["batches"], got["spans"], got["roots"], got["paired"]) == (3, 3, 1, 1)
    with pytest.raises(ValueError, match="抽样"):
        traces.result("C", 100, 200, 240000)
    traces.accept(packet(120, "Role.Ping", b"m"*8, trace_id=b"y"*16))
    with pytest.raises(ValueError, match="父子"):
        traces.result("C", 100, 200, 100)
    traces.accept(packet(150, "Gate System_Ping", trace_id=b"z"*16))
    with pytest.raises(ValueError, match="父子"):
        traces.result("C", 100, 200, 100)


def test_trace_http_accepts_protobuf_and_reports_rejection():
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen
    from bench.trace_receiver import Traces
    traces = Traces()
    with traces.listen() as port:
        url = f"http://127.0.0.1:{port}/v1/traces"
        headers = {"Content-Type": "application/x-protobuf"}
        with urlopen(Request(url, packet(12, "test"), headers), timeout=2) as response:
            assert response.status == 200
        with pytest.raises(HTTPError):
            urlopen(Request(url, b"broken", headers), timeout=2)
    assert traces.batches == 1 and traces.errors
    with pytest.raises(ValueError, match="接收"):
        traces.result("C", 1, 20, 100)


def values(role, step, enabled=True):
    text = f"""process_start_time_seconds 123
process_cpu_seconds_total {10 + step}
go_memstats_alloc_bytes_total {5000 + step*100}
go_memstats_mallocs_total {100 + step}
go_gc_duration_seconds_count {9 + step}
go_gc_duration_seconds_sum {0.2 + step/1000}
go_sched_gomaxprocs_threads 4
go_gc_gogc_percent 100
go_gc_gomemlimit_bytes 99999
"""
    if role == "gate":
        text += f'tx_msgq_downlink_published_total{{kind="session"}} {2+step}\n'
        text += f'tx_msgq_downlink_publish_seconds_count{{kind="session"}} {2+step if enabled else 0}\n'
    elif enabled:
        text += f'tx_actor_protocol_seconds_count{{channel="gate",command="System_Ping"}} {2+step}\n'
    return text


@pytest.mark.parametrize("bad", ["missing", "reset", "pid", "late", "wrong-switch", "wrong-start", ""])
def test_measurement_fails_closed_without_changing_gate_verdict(tmp_path, advance_time, monkeypatch, bad):
    from bench import observation
    enabled = bad == "wrong-switch"
    nodes = {k: dict(service=k, metricsUrl=k, mutexUrl=k+"-mutex", pid=3, processId="p-"+k, instanceId=k)
             for k in ("game", "gate")}
    sample = observation.Observation("A", tmp_path)
    sample.nodes = nodes
    sample.arm(dict(Seconds=10, Start="2026-01-01T00:00:00+00:00"), 1)

    def read(url, timeout):
        step = int(time.monotonic() > 2)
        if url.endswith("-mutex"):
            return json.dumps(dict(pid=4 if bad == "pid" else 3, mutexWaitSeconds=step/10)).encode()
        text = values(url, -step if bad == "reset" else step, enabled)
        if bad == "wrong-start" and step:
            text = text.replace("seconds 123", "seconds 124")
        if bad == "missing":
            text = text.replace("process_cpu_seconds_total", "unknown")
        return text.encode()

    monkeypatch.setattr(observation, "read_url", read)
    advance_time(1.1 if bad == "late" else .5)
    assert not sample.poll()
    advance_time(11-time.monotonic())
    assert sample.poll()
    sample.analyze()
    if bad:
        assert sample.problems
    else:
        assert not sample.problems
        assert sample.costs(100)["cpuUS"] == 20000
        assert sample.costs(100)["allocBytes"] == 2


@pytest.mark.parametrize("fault", ["empty", "missing-start", "reset", "interrupt"])
def test_periodic_http_success_alone_is_insufficient(tmp_path, advance_time, monkeypatch, fault):
    from bench import observation
    obs = observation.Observation("B", tmp_path)
    obs.nodes = {"game": dict(pid=3, processId="p-game", instanceId="game", service="game",
                              metricsUrl="game", mutexUrl="mutex")}
    obs.arm(dict(Seconds=10), 1)

    def read(url, timeout):
        if url == "mutex":
            return b'{"pid":3,"mutexWaitSeconds":1}'
        if time.monotonic() == 8.5:
            if fault == "interrupt":
                raise InterruptedError("停止")
            return b"" if fault == "empty" else values("game", 4).encode()
        return values("game", int(time.monotonic() > 2), fault != "missing-start" or time.monotonic() > 2).encode()

    monkeypatch.setattr(observation, "read_url", read)
    advance_time(.5)
    obs.poll()
    advance_time(8)
    if fault == "interrupt":
        with pytest.raises(InterruptedError):
            obs.poll()
        return
    obs.poll()
    advance_time(2.5)
    assert obs.poll()
    obs.analyze()
    assert obs.problems


def test_compare_requires_all_nine_matching_rounds(tmp_path, advance_time, monkeypatch):
    from bench import compare, observation
    from bench.coordinator import write

    paths = []
    for i, group in enumerate("ABCBCACAB"):
        path = tmp_path / str(i)
        path.mkdir()
        paths.append(path)
        start = datetime(2026, 1, 1, i, tzinfo=timezone.utc)
        plan = dict(RunID=str(i), Start=start.isoformat(), Target="managed", Seconds=120, Sessions=1)
        evidence = dict(runID=str(i), environmentRunId=f"env-{i}", manifestSHA256=str(i)*64,
                        status="passed", plannedUp=2400, plannedDown=2400, serverEvidence=dict(status="passed"))
        latency = 4000 if group == "A" else 4500 if group == "B" else 5100
        summary = dict(RunID=str(i), NetworkStarted=2400, InWindow=2399, InCleanup=1, DownInWindow=2399,
                       DownInCleanup=1, LoadSatisfied=True, ClientPassed=True, PlannedUp=2400,
                       CompletedUp=2400, ExpectedDown=2400, CompletedDown=2400,
                       Latency={k: dict(p99Us=latency) for k in ("Response", "PlannedResponse", "Send", "Schedule")})
        for key, data in (("run", plan), ("evidence", evidence), ("summary", summary), ("manifest", {}),
                          ("topology", dict(instances=dict(game="game", gate="gate", login="login")))):
            write(path / f"{key}.json", data)
        (path / "environment").mkdir()
        write(path/"environment/environment.json",
              dict(runId=evidence["environmentRunId"], containers={"redis": dict(image="test-redis")}))
        obs = observation.Observation(group, path)
        obs.port = 1234
        flags = [f"--metrics-{k}={str(group != 'A').lower()}" for k in ("publish-timing", "unary", "actor")]
        nodes = {}
        for pid, name in enumerate(("gate", "game"), 4):
            trace = {} if group != "C" else dict(OTEL_SERVICE_NAME=f"txgame-{name}", OTEL_TRACES_SAMPLER_ARG="0.01",
                                                OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="http://127.0.0.1:1234/v1/traces")
            nodes[name] = dict(pid=pid, service=name, log=name, processId="p-"+name, instanceId=name,
                               metricsUrl=name, mutexUrl=name+"-mutex",
                               observation=dict(flags=flags, group=group, trace=trace))
            (path/"environment"/name).touch()
        obs.bind(nodes)
        if group == "C":
            ts = int(start.timestamp())*10**9
            for n in range(1, 25):
                obs.traces.accept(packet(ts, "Gate System_Ping", trace_id=n.to_bytes(16)))
                obs.traces.accept(packet(ts, "Role.Ping", b"r"*8, trace_id=n.to_bytes(16)))
        base = time.monotonic() + 1
        obs.arm(plan, base)

        def read(url, timeout):
            if url.endswith("-mutex"):
                return json.dumps(dict(pid=nodes[url[:-6]]["pid"], mutexWaitSeconds=1)).encode()
            return values(url, int(time.monotonic()-base >= 120), group != "A").encode()

        monkeypatch.setattr(observation, "read_url", read)
        for _, due in observation.schedule(group, 120):
            advance_time(base+due-time.monotonic())
            obs.poll()
        report = obs.finish(parse(["--target", "managed", "--sessions", "1", "--duration", "120s"]), evidence)
        assert report["status"] == "passed", report["problems"]
        for name, measured in report["processes"].items():
            assert measured["processId"] == "p-" + name and measured["instanceId"] == name
        assert len(report["requests"]) == (8 if group == "A" else 24)

    got = compare.compare(paths)
    assert not got["problems"]
    assert got["rounds"][0]["values"]["upPerSecond"] == 2399/120
    assert got["pairs"]["B/A"]["ResponseP99US"]["budget"] == "within"
    assert got["pairs"]["C/A"]["ResponseP99US"]["budget"] == "investigate"
    assert got["pairs"]["C/B"]["ResponseP99US"]["difference"]["median"] == 600
    assert compare.compare(paths[::-1])["problems"]
    assert compare.compare(paths[:8])["problems"]
    assert compare.compare(paths[:3]*3)["problems"]
    write(paths[2]/"environment/environment.json", dict(runId="env-2", containers={"redis": dict(image="changed")}))
    assert compare.compare(paths)["problems"]
    write(paths[2]/"environment/environment.json", dict(runId="env-2", containers={"redis": dict(image="test-redis")}))
    write(paths[2]/"manifest.json", dict(other=True))
    assert compare.compare(paths)["problems"]
    write(paths[2]/"manifest.json", {})
    changed = json.loads((paths[2]/"observation.json").read_bytes())
    changed["processes"]["gate"]["runtime"]["go_sched_gomaxprocs_threads"] = 1
    write(paths[2]/"observation.json", changed)
    assert compare.compare(paths)["problems"]
    changed["processes"]["gate"]["runtime"]["go_sched_gomaxprocs_threads"] = 4
    write(paths[2]/"observation.json", changed)
    assert not compare.compare(paths)["problems"]
    evidence["status"] = "failed"
    write(paths[-1]/"evidence.json", evidence)
    failed = compare.compare(paths)
    assert failed["problems"] and len(failed["rounds"]) == 9 and "pairs" not in failed


def test_budget_noise_zero_and_threshold():
    from bench.compare import paired
    for baseline, other, expected in (([100]*3, [105]*3, "within"), ([100]*3, [106, 105, 105], "review"),
                                     ([100, 106, 100], [120]*3, "review"), ([0]*3, [1]*3, "unavailable")):
        metric = paired("B/A", "cpuUS", baseline, other)
        assert metric["budget"] == expected
        if not baseline[0]:
            assert metric["ratio"]["values"] == [None]*3
            assert metric["difference"]["median"] == 1

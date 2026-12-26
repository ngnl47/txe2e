"""本机托管开销证据。独立于 SID、Ack 与客户端通过条件。"""
from datetime import datetime
from http.client import HTTPException
import json
import math
import platform
import time
from urllib.request import urlopen

from prometheus_client.parser import text_string_to_metric_families

from bench.coordinator import write
from bench.trace_receiver import Traces
from tools.prepare import digest


FILES = ("manifest.json", "topology.json", "run.json", "evidence.json", "summary.json", "environment/environment.json")
COUNTERS = ("process_cpu_seconds_total", "go_memstats_alloc_bytes_total", "go_memstats_mallocs_total",
            "go_gc_duration_seconds_count", "go_gc_duration_seconds_sum")
RUNTIME = ("go_sched_gomaxprocs_threads", "go_gc_gogc_percent", "go_gc_gomemlimit_bytes")
PUBLISHED = "tx_msgq_downlink_published_total"
TIMING = "tx_msgq_downlink_publish_seconds_count"
PING = "tx_actor_protocol_seconds_count"


def schedule(group, seconds):
    yield "before", -.5
    if group != "A":
        for index, offset in enumerate(range(0, seconds, 15)):
            if offset + 7.5 < seconds:
                yield f"scrape-{index}", offset + 7.5
    yield "after", seconds


def read_url(url, timeout):
    with urlopen(url, timeout=timeout) as response:
        if response.status != 200:
            raise ValueError(f"HTTP {response.status}")
        return response.read()


def snapshot(raw, node, group):
    values = {}
    required = {*COUNTERS, *RUNTIME, "process_start_time_seconds"}
    if "mutexUrl" in raw:
        mutex = json.loads(raw["mutexUrl"])
        if mutex["pid"] != node["pid"]:
            raise ValueError("锁等待 PID 与本轮进程不符")
        values["mutexWaitSeconds"] = mutex["mutexWaitSeconds"]
    gate = node["service"] == "gate"
    if gate:
        required.update((PUBLISHED, TIMING))
    elif group != "A":
        required.add(PING)
    for family in text_string_to_metric_families(raw["metricsUrl"].decode()):
        for sample in family.samples:
            name, labels = sample.name, sample.labels
            if name in (PUBLISHED, TIMING):
                if not gate or labels.get("kind") != "session":
                    continue
            elif name == PING:
                if gate or labels.get("channel") != "gate" or labels.get("command") != "System_Ping":
                    continue
            elif name not in required and name != "go_memstats_heap_alloc_bytes":
                continue
            if name in values:
                raise ValueError(f"重复指标 {name}")
            values[name] = sample.value
    missing = required - values.keys()
    if missing:
        raise ValueError(f"缺少指标 {sorted(missing)}")
    if any(not math.isfinite(v) or v < 0 for v in values.values()):
        raise ValueError("无效的运行时读数")
    return values


class Observation:
    def __init__(self, group, work):
        self.work = work
        self.group = group
        self.traces = Traces()
        self.nodes = {}
        self.requests = []
        self.problems = []
        self.samples = {}
        self.processes = {}
        self.cpu = time.thread_time()

    def bind(self, nodes):
        self.nodes = {name: n for name, n in nodes.items() if n["service"] in ("gate", "game")}
        enabled = "false" if self.group == "A" else "true"
        flags = [f"--metrics-{key}={enabled}" for key in ("publish-timing", "unary", "actor")]
        for name, node in self.nodes.items():
            trace = {}
            if self.group == "C":
                trace = dict(OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=f"http://127.0.0.1:{self.port}/v1/traces",
                             OTEL_TRACES_SAMPLER_ARG="0.01", OTEL_SERVICE_NAME=f"txgame-{name}")
                if node["service"] == "game":
                    self.traces.games.add(trace["OTEL_SERVICE_NAME"])
            if node.get("observation") != dict(group=self.group, flags=flags, trace=trace):
                self.problems.append(f"{name} 启动参数与对照组不符")

    def arm(self, plan, start_mono):
        self.start = start_mono
        self.seconds = plan["Seconds"]
        self.pending = iter(schedule(self.group, self.seconds))
        self.next = next(self.pending)

    def fetch(self, name, node, phase, due, deadline):
        files = {}
        keys = ("metricsUrl", "mutexUrl") if phase in ("before", "after") else ("metricsUrl",)
        for key in keys:
            path = self.work / f"{name}.{phase}.{key.removesuffix('Url')}"
            row = dict(node=name, phase=phase, due=due, start=time.monotonic()-self.start, file=path.name)
            self.requests.append(row)
            try:
                remaining = deadline - row["start"]
                if remaining <= 0:
                    raise TimeoutError("错过采集窗口")
                body = read_url(node[key], remaining)
                row.update(status=200, bytes=len(body))
            except (HTTPException, OSError, ValueError, KeyError) as exc:
                row.update(status=getattr(exc, "code", None), error=str(exc))
                raise
            finally:
                row["end"] = time.monotonic() - self.start
            path.write_bytes(body)
            files[key] = path
            if key == "metricsUrl":
                timestamp = row["end"]
            if row["end"] > deadline:
                raise TimeoutError("采集结束超出窗口")
        self.samples[name, phase] = timestamp, files

    def poll(self):
        """借用放行后的结算轮询。错过的抓取不补抓，不移动发流和结算期限。"""
        while self.next and time.monotonic() - self.start >= self.next[1]:
            phase, due = self.next
            self.next = next(self.pending, None)
            deadline = 0 if phase == "before" else due + 1
            if phase.startswith("scrape"):
                deadline = min(deadline, self.seconds)
            for name, node in self.nodes.items():
                try:
                    self.fetch(name, node, phase, due, deadline)
                except InterruptedError:
                    raise
                except (HTTPException, OSError, ValueError, KeyError) as exc:
                    self.problems.append(f"{name} {phase} {exc}")
        return self.next is None

    def analyze(self):
        # 解析所有原始抓取与相邻增量的成本留到托管环境回收后，不占用最终 Ack 期限。
        for name, node in self.nodes.items():
            try:
                self.processes[name] = self.measure(name, node)
            except (KeyError, ValueError, TypeError, OSError) as exc:
                self.problems.append(f"{name} 快照不可用 {exc}")

    def measure(self, name, node):
        checks = (PUBLISHED, TIMING) if node["service"] == "gate" else (PING,)

        def read(phase):
            stamp, files = self.samples[name, phase]
            return stamp, snapshot({k: path.read_bytes() for k, path in files.items()}, node, self.group)

        phases = iter(schedule(self.group, self.seconds))
        begin, a = read(next(phases)[0])
        previous = a
        for phase, _ in phases:
            end, b = read(phase)
            if any(a[k] != b[k] for k in (*RUNTIME, "process_start_time_seconds")):
                raise ValueError(f"{phase} 进程或运行参数变化")
            if any(b.get(k, 0) < previous.get(k, 0) for k in (*COUNTERS, *checks)):
                raise ValueError(f"{phase} 累计值回退")
            previous = b
        delta = {k: b.get(k, 0) - a.get(k, 0) for k in (*COUNTERS, *checks, "mutexWaitSeconds")}
        if delta["mutexWaitSeconds"] < 0:
            raise ValueError("锁等待累计值回退")
        if PUBLISHED in delta and not delta[PUBLISHED]:
            raise ValueError("无会话发布")
        if (delta[checks[-1]] > 0) != (self.group != "A"):
            raise ValueError("计时增量与组别不符")
        return dict(pid=node["pid"], processId=node["processId"], instanceId=node["instanceId"], service=node["service"],
                    runtime={k: a[k] for k in RUNTIME}, before=a, after=b, delta=delta,
                    seconds=end-begin, cores=delta["process_cpu_seconds_total"]/(end-begin))

    def costs(self, sent):
        def unit(key):
            return sum(p["delta"][key] for p in self.processes.values()) / sent
        return dict(cpuUS=unit("process_cpu_seconds_total")*1e6, allocBytes=unit("go_memstats_alloc_bytes_total"),
                    allocs=unit("go_memstats_mallocs_total"), mutexUS=unit("mutexWaitSeconds")*1e6)

    def finish(self, args, evidence):
        """接收端随服务退出后再核算。失败轮不输出局部成本。"""
        if self.samples:
            self.analyze()
        report = dict(status="unavailable", problems=self.problems, runID=evidence["runID"],
                      host=platform.node(), python=platform.python_version(),
                      environmentRunId=evidence.get("environmentRunId"), manifestSHA256=evidence.get("manifestSHA256"),
                      group=self.group, ramp=args.ramp, prepareSeconds=args.prepare_seconds,
                      processes=self.processes, requests=self.requests, trace=self.traces.stats,
                      coordinatorCPUSeconds=time.thread_time()-self.cpu)
        if evidence["status"] != "passed" or evidence["serverEvidence"]["status"] != "passed":
            self.problems.append("托管验收未通过")
        try:
            plan = json.loads((self.work / "run.json").read_bytes())
            summary = json.loads((self.work / "summary.json").read_bytes())
            report["files"] = {name: digest(self.work / name) for name in FILES}
            sent = summary["NetworkStarted"]
            errors = {}
            for name, node in self.nodes.items():
                with (self.work / "environment" / node["log"]).open("rb") as log:
                    errors[name] = sum(b"traces export:" in line or "Trace 关闭未完成".encode() in line
                                       for line in log)
            self.traces.stats["exportErrorLines"] = errors
            if any(errors.values()):
                self.problems.append("服务日志出现 Trace 导出或关闭错误")
            start = round(datetime.fromisoformat(plan["Start"]).timestamp()*1e6)*1000
            self.traces.result(self.group, start, start + plan["Seconds"]*10**9, sent)
            if not self.problems:
                report.update(status="passed", costs=self.costs(sent))
        except (KeyError, ValueError, OSError, TypeError) as exc:
            self.problems.append(str(exc))
        write(self.work / "observation.json", report)
        return report

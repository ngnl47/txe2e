"""本机发生器。托管模式持有 clusterctl，外部模式只持有本轮分片。"""
from contextlib import contextmanager, ExitStack, nullcontext
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import subprocess
import time
from urllib.request import urlopen

from bench.artifacts import local_platform, verify
from bench.coordinator import coordinate, make_manifest, new_evidence, shard_argv, summarize, write
from tools.check_environment import check, command, process, read


@contextmanager
def managed(bundle, work, topology, profile, sessions, evidence, observation):
    topology = Path(topology)
    declaration = json.loads(topology.read_bytes())
    roles = list(declaration["instances"].values())
    if roles.count("login") != 1 or not roles.count("game") or not roles.count("gate"):
        raise ValueError("大厅压测需要一个 Login 和至少一个 Game 与 Gate")
    if sessions % roles.count("gate"):
        raise ValueError("托管场景需要会话均分到各 Gate")
    write(work / "topology.json", declaration)
    args = [bundle / "clusterctl", "up", "--bench-profile", profile, "--archive",
            bundle / "program-bench.tar.gz", "--topology-file", work / "topology.json",
            "--run-dir", work / "environment"]
    if observation:
        args.extend(["--game-metrics", "--bench-observation", observation.group])
        if observation.group == "C":
            args.extend(["--otlp-port", str(observation.port)])
    with process(args, work, work / "environment.log") as owner:
        ready = read(owner, 180)
        check(ready["type"] == "ready", "环境未就绪")
        nodes = ready["nodes"]
        check({k: v["service"] for k, v in nodes.items()} == declaration["instances"], "环境拓扑不符")
        login, = [n["httpUrl"] for n in nodes.values() if n["service"] == "login"]
        gates = {k: n for k, n in nodes.items() if n["service"] == "gate"}
        evidence["environmentRunId"] = ready["runId"]
        try:
            if observation:
                observation.bind(nodes)
            yield login, gates
        finally:
            command(owner, "stop")
    report = json.loads((work / "environment/environment.json").read_bytes())
    check(owner.returncode == 0 and report["status"] == "stopped" and report["runId"] == ready["runId"],
          "托管环境未正常回收")
    check({(n["node"], n["pid"]) for n in report["nodes"]} == {(k, n["pid"]) for k, n in nodes.items()}
          and all(n["exitCode"] == 0 for n in report["nodes"]), "就绪实例缺少正常退出记录")
    containers = report["containers"]
    check(set(containers) == {"redis", "mongo", "etcd", "nats"} and all(c["stopped"] for c in containers.values()),
          "托管依赖未全部回收")


def stop_all(processes, grace=5):
    for child in processes:
        if child.poll() is None:
            child.terminate()
    deadline = time.monotonic() + grace
    while any(p.poll() is None for p in processes) and time.monotonic() < deadline:
        time.sleep(.02)
    forced = []
    for child in processes:
        if child.poll() is None:
            forced.append(child.pid)
            child.kill()
        child.wait()
    return forced


def run_shards(binary, work, plan, gates, ramp, evidence, observation):
    processes = {}
    start = datetime.fromisoformat(plan["Start"]).timestamp()
    start_mono = time.monotonic() + start - time.time()
    if observation:
        observation.arm(plan, start_mono)

    def wait_row(sid, filename, deadline):
        path = work / filename
        while time.monotonic() < deadline:
            if any(p.poll() is not None for p in processes.values()):
                raise RuntimeError(f"等待 {sid} 时已有分片提前退出")
            # 只在放行后借用原有等待循环。窗口结束的快照必须早于关闭许可。
            if observation and "releasedAt" in evidence and not observation.poll():
                time.sleep(.02)
                continue
            if path.exists():
                return json.loads(path.read_bytes())
            time.sleep(.02)
        raise TimeoutError(f"等待 {filename} 超时")

    def capture(gid, phase):
        with urlopen(gates[gid]["metricsUrl"], timeout=2) as response:
            text = response.read().decode()
        (work / f"{gid}.{phase}.metrics").write_text(text)
        return text

    def execute(files):
        return subprocess.run([binary, "summarize", "--manifest", "run.json", *files],
                              cwd=work, capture_output=True, text=True, timeout=30)

    with ExitStack() as stack:
        try:
            for shard in plan["Shards"]:
                sid = shard["ID"]
                log = stack.enter_context((work / (sid + ".log")).open("w"))
                processes[sid] = subprocess.Popen(shard_argv(binary, plan, sid, ramp), cwd=work,
                                                  stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            coordinate(plan, evidence, start_mono, wait_row, lambda value: write(work / "release.json", value),
                       gates, capture, lambda sid, value: write(work / (sid + ".result.json.close.json"), value))
            # 托管分片保持连接到最终取证，txbench 的关闭许可期限为窗口结束后 60 秒。
            deadline = start_mono + plan["Seconds"] + (70 if gates else 25)
            while any(p.poll() is None for p in processes.values()):
                if any(p.poll() not in (None, 0) for p in processes.values()):
                    raise RuntimeError("分片失败，停止同轮进程")
                if time.monotonic() >= deadline:
                    raise TimeoutError("统计收尾和资源回收超时")
                time.sleep(.02)
        except (Exception, KeyboardInterrupt) as exc:
            evidence["problems"].append(str(exc) or "运行中断")
        finally:
            evidence["forcedPIDs"] = stop_all(list(processes.values()))
            if evidence["forcedPIDs"]:
                evidence["problems"].append("分片被强制结束")
            evidence["processes"] = [dict(shardID=sid, pid=p.pid, exitCode=p.returncode)
                                     for sid, p in processes.items()]
    results = {sid: (work / (sid + ".result.json"), child.returncode) for sid, child in processes.items()}
    summarize(work, plan, evidence, results, execute)


def run(args):
    bundle, work = args.bundle.resolve(), args.output.resolve()
    build = verify(bundle, args.target, local_platform())
    work.mkdir(mode=0o700, parents=True, exist_ok=False)
    shutil.copyfile(bundle / "manifest.json", work / "manifest.json")
    evidence = new_evidence(args.target, args.run_id, args.sessions, args.duration, args.down_rate)
    evidence["clockScope"] = "same-host"
    observation = None
    if args.observation:
        from bench.observation import Observation
        observation = Observation(args.observation, work)
    if args.target == "managed":
        environment = managed(bundle, work, args.topology, "pong" if args.down_rate == 20 else "alternate",
                              args.sessions, evidence, observation)
    else:
        environment = nullcontext((args.login, {}))
    try:
        with ExitStack() as stack:
            if observation:
                observation.port = stack.enter_context(observation.traces.listen())
            login, gates = stack.enter_context(environment)
            plan = make_manifest(args.target, args.run_id, login, args.server, args.sessions, args.duration,
                                 args.down_rate, [f"client-{i}" for i in range(args.shards)], build)
            plan["Start"] = (datetime.now(timezone.utc) + timedelta(seconds=args.prepare_seconds)).isoformat()
            write(work / "run.json", plan)
            run_shards(bundle / "txbench", work, plan, gates, args.ramp, evidence, observation)
    except (Exception, KeyboardInterrupt) as exc:
        evidence["problems"].append(str(exc) or "运行中断")
        evidence["status"] = "failed"
    write(work / "evidence.json", evidence)
    return evidence, observation.finish(args, evidence) if observation else None

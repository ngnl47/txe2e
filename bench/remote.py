"""跨机托管。prepare 只组装已交付的制品，run 才联络指定宿主。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import time

from bench.artifacts import verify
from bench.coordinator import coordinate, make_manifest, new_evidence, shard_argv, summarize, write
from tools.prepare import digest


def shard_names(inventory):
    hosts = inventory["hosts"]
    roles = [h["role"] for h in hosts]
    if "bot" not in roles or "gate" not in roles:
        raise ValueError("跨机压测至少需要一个 Gate 和一个发生器宿主")
    if len({h["id"] for h in hosts}) != len(hosts):
        raise ValueError("重复宿主 ID")
    for h in hosts:
        if h["ssh"].startswith("-"):
            raise ValueError("无效宿主声明")
        if h["role"] != "deps" and h.get("procs", 0) <= 0:
            raise ValueError("必须显式指定 P")
        if bool(h.get("shards")) != (h["role"] == "bot"):
            raise ValueError("仅 bot 宿主需要启动发生器分片")
    assigned = [s for h in hosts for s in h.get("shards", [])]
    if any(not re.fullmatch(r"[a-zA-Z0-9_-]+", s) for s in assigned):
        raise ValueError("分片 ID 必须可安全用于文件名")
    if len(set(assigned)) != len(assigned):
        raise ValueError("分片必须只属于一个宿主")
    return assigned


def prepare(inventory, bundle, output, sessions, seconds, preparation, down_rate=50, server_id=1001, ramp="25ms", *, run_id):
    if preparation < 30 or down_rate not in (20, 50):
        raise ValueError("跨机准备时间至少 30 秒，下行需为 20 或 50")
    hosts = inventory["hosts"]
    names = shard_names(inventory)
    if sessions % sum(h["role"] == "gate" for h in hosts):
        raise ValueError("跨机验收的会话数须能均分到各 Gate")
    build = verify(bundle, "managed", "linux/amd64")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    write(output / "inventory.json", inventory)
    shutil.copyfile(bundle / "manifest.json", output / "manifest.json")
    # 由 clusterctl 解释服务端配置、依赖及就绪条件，编排端只补发生器命令。
    with tempfile.TemporaryDirectory(dir=output) as temp:
        stage = Path(temp) / "stage"
        subprocess.run([bundle / "clusterctl", "bench-stage", "--archive", bundle / "program-bench.tar.gz",
                        "--inventory", output / "inventory.json", "--run-id", run_id, "--output", stage,
                        "--bench-profile", "pong" if down_rate == 20 else "alternate"], check=True)
        (stage / "hosts").rename(output / "hosts")
        shutil.copy2(bundle / "txbench", stage / "txbench")
        shutil.copyfile(Path(__file__).with_name("worker.py"), stage / "worker.py")
        files = {str(path.relative_to(stage)): digest(path) for path in stage.rglob("*") if path.is_file()}
        if files["server"] != build["ServerSHA256"] or files["txbench"] != build["ClientSHA256"]:
            raise ValueError("部署程序与已核验的制品摘要不符")
        write(stage / "package.json", {"files": files})
        with tarfile.open(output / "package.tar.gz", "w:gz") as archive:
            for path in stage.iterdir():
                archive.add(path, arcname=path.name)

    specs = {h["id"]: output / "hosts" / h["id"] / "spec-template.json" for h in hosts}
    rows = {name: json.loads(spec.read_bytes()) for name, spec in specs.items()}
    login, = [row["LoginURL"] for row in rows.values() if "LoginURL" in row]
    plan = make_manifest("managed", run_id, login, server_id, sessions, seconds, down_rate, names, build)
    for host in hosts:
        if host["role"] == "bot":
            row = rows[host["id"]]
            row["commands"] = [dict(id=sid, argv=shard_argv("./txbench", plan, sid, ramp),
                                    env={"GOMAXPROCS": str(host["procs"])}) for sid in host["shards"]]
            write(specs[host["id"]], row)
    # 完整部署目录可离线核查。Start 只在各宿主上传结束后冻结。
    write(output / "manifest-template.json", plan)
    files = {str(p.relative_to(output)): digest(p) for p in output.rglob("*") if p.is_file()}
    write(output / "deployment.json", dict(preparationSeconds=preparation, files=files))
    return plan


def ssh_options(inventory):
    return ["-i", inventory["identityFile"], "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "ConnectTimeout=10"]


def ssh(inventory, host, argv, check=True):
    args = ["ssh", *ssh_options(inventory), host["ssh"], shlex.join(argv)]
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=25, check=check)
    except subprocess.CalledProcessError as e:
        # 保留传输层诊断，不重试可能已执行的远端控制操作。
        raise RuntimeError(f"SSH {host['id']} ({host['ssh']}) exit={e.returncode}: {(e.stderr or '').strip()}") from e


def copy(inventory, host, local, remote, download=False):
    source, target = str(local), host["ssh"] + ":" + remote
    if download:
        source, target = target, source
    subprocess.run(["scp", *ssh_options(inventory), source, target], check=True, timeout=300)


def control(inventory, host, path, value, result=None):
    # 控制文件通过一次 SSH 原子发布并短等取证结果，不受大文件传输时限影响。
    script = """import json,sys,time
from pathlib import Path
p=Path(sys.argv[1]); tmp=p.with_suffix('.tmp')
tmp.write_text(sys.argv[2]); tmp.replace(p)
if sys.argv[3]:
    result=Path(sys.argv[3]); end=time.monotonic()+8
    while not result.exists():
        if time.monotonic()>=end: raise TimeoutError('取证文件超时')
        time.sleep(.05)
    print(result.read_text())
"""
    event = dict(host=host["id"], file=str(path), start=datetime.now(timezone.utc).isoformat())
    started = time.monotonic()
    try:
        response = ssh(inventory, host, ["python3", "-c", script, str(path), json.dumps(value), str(result or "")])
        row = json.loads(response.stdout) if result else None
        event["status"] = "passed"
        return row
    except Exception as e:
        event.update(status="failed", error=str(e))
        raise
    finally:
        event["seconds"] = time.monotonic() - started
        if inventory.get("_controlLog"):
            with Path(inventory["_controlLog"]).open("a") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")


def upload_package(inventory, host, archive, target, expected):
    # 内网预分发只作为缓存，摘要不一致时仍走上传和后续核验。
    cache = "/tmp/txbench-cache/" + expected + ".tar.gz"
    existing = ssh(inventory, host, ["sha256sum", cache], check=False)
    if existing.returncode == 0 and existing.stdout.split()[0] == expected:
        ssh(inventory, host, ["cp", cache, target])
    else:
        copy(inventory, host, archive, target)


def read_remote(inv, host, path):
    # 仅文件尚未生成时继续轮询，传输或读取错误保留为本轮失败。
    script = 'if test -f "$1"; then cat "$1"; else echo null; fi'
    return json.loads(ssh(inv, host, ["sh", "-c", script, "read", path]).stdout)


def wait_files(group, filename, deadline, read):
    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("等待 " + filename + " 超时")
        return left

    while True:
        values = []
        for h in group:
            remaining()
            values.append(read(h, filename))
        remaining()
        if all(v is not None for v in values):
            return values
        for h, value in zip(group, values):
            if value is not None or filename == "host-result.json":
                continue
            remaining()
            done = read(h, "host-result.json")
            if done is not None:
                raise RuntimeError("宿主提前结束：" + h["id"] + " " + json.dumps(done))
        time.sleep(min(1, remaining()))


def launch_script(directory):
    return "cd " + shlex.quote(directory) + " || exit; nohup python3 worker.py --spec spec.json > supervisor.log 2>&1 < /dev/null &"


def stop_host(inv, host, directory):
    # 已退出就直接取证。未退出则在同次 SSH 内通知并短等，长排水仍沿用原 60 秒上界。
    deadline = time.monotonic() + 60
    script = """import sys,time
from pathlib import Path
root=Path(sys.argv[1]); result=root/'host-result.json'
if not result.exists(): (root/'stop').touch()
end=time.monotonic()+8
while not result.exists() and time.monotonic()<end: time.sleep(.05)
if result.exists(): print(result.read_text())
"""
    response = ssh(inv, host, ["python3", "-c", script, directory])
    if response.stdout.strip():
        return json.loads(response.stdout)
    return wait_files([host], "host-result.json", deadline,
                      lambda h, name: read_remote(inv, h, directory + "/" + name))[0]


def stop_hosts(inv, started, specs, evidence):
    # 阶段间保持依赖顺序，同阶段并行，未确认业务退出时保留存储依赖。
    business_unknown = False
    exits = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for role in ("bot", "gate", "game", "deps"):
            group = [h for h in started if h["role"] == role]
            if role == "deps" and business_unknown:
                for h in group:
                    evidence["problems"].append(h["id"] + ": 业务进程退出未确认，依赖保留至自身监管期限")
                continue
            pending = {h["id"]: pool.submit(stop_host, inv, h, specs[h["id"]]["remoteDirectory"])
                       for h in group if h["id"] not in evidence["hosts"]}
            for h in group:
                name = h["id"]
                try:
                    if name in pending:
                        evidence["hosts"][name] = pending[name].result()
                    result = evidence["hosts"][name]
                    # 同一宿主可能同时运行 Gate 与 Login，必须逐项确认，不能只信宿主状态。
                    expected = {c["id"] for c in specs[name]["commands"]}
                    rows = result.get("processes", [])
                    codes = {}
                    for row in rows:
                        command_id = row.get("id")
                        if command_id in expected:
                            codes[command_id] = row.get("exitCode") if command_id not in codes else None
                    if role == "bot":
                        exits.update({sid: code for sid, code in codes.items() if type(code) is int})
                    if (len(rows) != len(expected) or codes.keys() != expected
                            or any(type(code) is not int for code in codes.values())):
                        raise ValueError("缺少本轮进程退出记录")
                    allowed = (0, 130) if role == "deps" else (0,)
                    if (result["status"] != "passed" or result.get("forcedPIDs") or result.get("problems")
                            or any(code not in allowed for code in codes.values())
                            or role != "bot" and not result.get("stopRequested")
                            or role == "deps" and result.get("dependencyCleanup", {}).get("exitCode") != 0):
                        evidence["problems"].append(name + " 未正常结束")
                except Exception as e:
                    if role in ("gate", "game"):
                        business_unknown = True
                    evidence["problems"].append(h["id"] + ": " + str(e))
    return exits


def run(output):
    deployment = json.loads((output / "deployment.json").read_bytes())
    for filename, expected in deployment["files"].items():
        if digest(output / filename) != expected:
            raise ValueError("准备后的文件摘要不匹配：" + filename)
    inv = json.loads((output / "inventory.json").read_bytes())
    inv["_controlLog"] = str(output / "control-events.jsonl")
    plan = json.loads((output / "manifest-template.json").read_bytes())
    if shard_names(inv) != [s["ID"] for s in plan["Shards"]]:
        raise ValueError("分片与主机声明不符")
    # 即使首轮只完成了部分上传或 SSH 应答丢失，也不沿用原运行身份重启。
    (output / "started").touch(exist_ok=False)
    hosts = inv["hosts"]
    bots = [h for h in hosts if h["role"] == "bot"]
    owners = {sid: h for h in bots for sid in h["shards"]}
    gates = {h["id"]: h for h in hosts if h["role"] == "gate"}
    dirs = {h["id"]: output / "hosts" / h["id"] for h in hosts}
    specs = {k: json.loads((path / "spec-template.json").read_bytes()) for k, path in dirs.items()}
    evidence = new_evidence("managed", plan["RunID"], plan["Sessions"], plan["Seconds"], plan["DownRate"])
    evidence["hosts"] = {}
    started = []
    collected = set()

    def remote(h):
        return specs[h["id"]]["remoteDirectory"]

    def upload(h):
        dest = remote(h)
        ssh(inv, h, ["mkdir", "-p", str(Path(dest).parent)])
        ssh(inv, h, ["mkdir", dest])
        for path in (output / "package.tar.gz", dirs[h["id"]] / "config.tar.gz"):
            target = dest + "/" + path.name
            expected = deployment["files"][str(path.relative_to(output))]
            if path.name == "package.tar.gz":
                upload_package(inv, h, path, target, expected)
            else:
                copy(inv, h, path, target)
            actual = ssh(inv, h, ["sha256sum", target]).stdout.split()[0]
            if actual != expected:
                raise ValueError("上传摘要错误：" + h["id"] + "/" + path.name)
            ssh(inv, h, ["tar", "-xzf", target, "-C", dest])

    def launch(h):
        dest = remote(h)
        copy(inv, h, dirs[h["id"]] / "spec.json", dest + "/spec.json")
        copy(inv, h, output / "run.json", dest + "/run.json")
        started.append(h)
        ssh(inv, h, ["sh", "-c", launch_script(dest)])

    def wait(group, filename, deadline):
        return wait_files(group, filename, deadline, lambda h, f: read_remote(inv, h, remote(h) + "/" + f))

    def wait_row(sid, filename, deadline):
        return wait([owners[sid]], filename, deadline)[0]

    def release(value):
        write(output / "release.json", value)
        for bot in bots:
            if time.monotonic() >= start_mono:
                raise TimeoutError("放行迟到")
            control(inv, bot, remote(bot) + "/release.json", value)

    def capture(gid, phase):
        gate = gates[gid]
        dest = remote(gate)
        row = control(inv, gate, dest + "/capture.json", {"phase": phase}, dest + "/" + phase + ".metrics.json")
        if row.get("error"):
            raise ValueError(row["error"])
        return row["text"]

    def permit(sid, value):
        bot = owners[sid]
        control(inv, bot, remote(bot) + "/" + sid + ".result.json.close.json", value)

    def execute(files):
        # 仅同包离线汇总可换机。优先使用刚取回证据的宿主，始终沿用已冻结的完整清单。
        candidates = (h for h in started if h["role"] == "bot")
        for bot in sorted(candidates, key=lambda h: h["id"] not in collected):
            dest = remote(bot)
            argv = [dest + "/txbench", "summarize", "--manifest", dest + "/run.json"]
            try:
                for path in files:
                    target = dest + "/" + path.name
                    copy(inv, bot, path, target)
                    argv.append(target)
                result = ssh(inv, bot, argv, check=False)
                # SSH 传输失败返回 255。txbench 判定未通过时返回 1，仍有有效的汇总结果。
                if result.returncode != 255:
                    evidence["summaryHost"] = bot["id"]
                    return result
                reason = "SSH exit=255 " + result.stderr.strip()
            except (OSError, subprocess.SubprocessError) as exc:
                reason = str(exc)
            evidence["problems"].append(f"汇总传输失败 {bot['id']}: {reason}")
        raise RuntimeError("所有已启动的发生器宿主均无法完成汇总")

    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(upload, hosts))
        start = datetime.now(timezone.utc) + timedelta(seconds=deployment["preparationSeconds"])
        start_mono = time.monotonic() + start.timestamp() - time.time()
        plan["Start"] = start.isoformat()
        write(output / "run.json", plan)
        for host in hosts:
            spec = specs[host["id"]]
            grace = 600 if host["role"] == "deps" else 90
            spec["deadline"] = (start + timedelta(seconds=plan["Seconds"] + grace)).isoformat()
            write(dirs[host["id"]] / "spec.json", spec)
        for role in ("deps", "game", "gate"):
            group = [h for h in hosts if h["role"] == role]
            for host in group:
                launch(host)
            if not all(row["ready"] is True for row in wait(group, "service-ready.json", start_mono)):
                raise RuntimeError(role + " 未就绪")
        for bot in bots:
            launch(bot)
        coordinate(plan, evidence, start_mono, wait_row, release, {g: specs[g] for g in gates}, capture, permit)
        results = wait(bots, "host-result.json", start_mono + plan["Seconds"] + 70)
        evidence["hosts"].update((h["id"], r) for h, r in zip(bots, results))
    except BaseException as e:
        evidence["problems"].append(str(e))
    finally:
        exits = stop_hosts(inv, started, specs, evidence)
        for host in started:
            directory = dirs[host["id"]]
            try:
                # 只下载本轮证据，排除程序、依赖数据及资产。
                script = "cd " + shlex.quote(remote(host)) + " && tar -czf evidence.tar.gz --exclude=package.json --exclude=compose.json *.json *.log"
                ssh(inv, host, ["sh", "-c", script])
                copy(inv, host, directory / "evidence.tar.gz", remote(host) + "/evidence.tar.gz", download=True)
                with tarfile.open(directory / "evidence.tar.gz") as archive:
                    archive.extractall(directory / "evidence", filter="data")
                collected.add(host["id"])
            except Exception as e:
                evidence["problems"].append("收集 " + host["id"] + ": " + str(e))
        if any(h["role"] == "bot" for h in started):
            results = {sid: (dirs[owners[sid]["id"]] / "evidence" / (sid + ".result.json"), code)
                       for sid, code in exits.items()}
            try:
                summarize(output, plan, evidence, results, execute)
            except Exception as e:
                evidence["problems"].append("汇总失败：" + str(e))
        if evidence["problems"]:
            evidence["status"] = "failed"
        write(output / "evidence.json", evidence)
    return evidence

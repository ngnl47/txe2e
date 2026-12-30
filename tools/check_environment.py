"""核对已交付的环境工具和普通玩家程序，只运行拓扑生命周期验收。"""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import select
import subprocess
import time


def log_events(text, message):
    """按顶层正文选择服务日志，保留完整事件供验收取证。"""
    events = []
    for line in text.splitlines():
        if line.startswith("{") and message in line:
            event = json.loads(line)
            if event.get("message") == message:
                events.append(event)
    return events


def actor_states(text, kind, uid):
    """按实体和日志顺序提取实例状态，避免把同进程的其他实例计入。"""
    states = []
    for event in log_events(text, "Actor 实例状态"):
        attrs = event["attrs"]
        if attrs["kind"] == kind and attrs["id"] == uid:
            states.append(attrs["state"])
    return states


def check(value, message):
    if not value:
        raise RuntimeError(message)


def check_replacement(old, new):
    """单服务原址重启时，进程与服务身份都应换代。Login 只核对 HTTP 地址。"""
    check(old["service"] == new["service"], "重启前后服务不符")
    for key in ("pid", "processId", "instanceId"):
        check(old[key] and new[key] and old[key] != new[key], f"重启未更换 {key}")
    address = "httpUrl" if old["service"] == "login" else "endpoint"
    check(old[address] and old[address] == new[address], f"原址重启改变 {address}")
    if old["service"] == "gate":
        check(old["wsUrl"] == new["wsUrl"], "原址重启改变 Gate 玩家入口")


def service_instances(ready):
    """组合进程只有进程身份。按就绪时的登记分别取得 Game 和 Pvp 实例，供后续换代核对。"""
    instances = dict(ready["nodes"])
    for name, host in ready["nodes"].items():
        if isinstance(host["service"], str):
            continue
        del instances[name]
        for service in host["service"]:
            check(service not in instances, f"服务实例名冲突 {service}")
            member, = [r for r in ready["members"]
                       if r["processID"] == host["processId"] and r["services"] == [service]]
            instances[service] = dict(host, service=service, instanceId=member["id"], endpoint=member["endpoint"])
    return instances


def check_split_members(rows, nodes):
    """核对按服务展开的完整登记，不能先滤掉尚未摘除的旧实例。"""
    expected = {n["instanceId"]: n for n in nodes.values()}
    check(len(expected) == len(nodes) == len(rows) and set(expected) == {r["id"] for r in rows},
          "当前服务实例与预期不符")
    for row in rows:
        node = expected[row["id"]]
        check(row["services"] == [node["service"]] and row["processID"] == node["processId"]
              and row["endpoint"] == node["endpoint"], f'{row["id"]} 登记归属或端点不符')
        check(row["status"] == "running" and (node["service"] == "login" or row["state"] == "work"),
              f'{row["id"]} 尚未就绪')


@contextmanager
def process(args, work, log, env=None):
    with log.open("w") as stream:
        child = subprocess.Popen(args, cwd=work, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=stream, env=env, bufsize=0)
        try:
            yield child
        finally:
            child.stdin.close()
            try:
                try:
                    child.wait(timeout=240)
                except subprocess.TimeoutExpired:
                    child.terminate()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
                    raise
            finally:
                child.stdout.close()


def read(child, timeout):
    # 使用无缓冲管道，每次只消费一条 JSON，保留同批后续事件。
    if not select.select([child.stdout], [], [], timeout)[0]:
        raise TimeoutError("等待进程输出超时")
    line = child.stdout.readline()
    check(line, "进程提前结束，请检查对应 stderr")
    return json.loads(line)


def command(child, op, **fields):
    child.stdin.write((json.dumps(dict(id=op, op=op, **fields)) + "\n").encode())
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        result = read(child, max(0, deadline - time.monotonic()))
        if result.get("type") == "result":
            check(result.get("id") == op and result.get("ok") is True, str(result))
            return result
    raise TimeoutError(op)


def login(bundle, ready, work, label):
    args = [bundle / "txbot", "--run-mode", "stdio", "--login", ready["nodes"]["login"]["httpUrl"]]
    if "arena" in ready["nodes"]:
        args += ["--battle-config", ready["nodes"]["arena"]["battleConfig"]]
    with process(args, work, work / (label + "-player.log")) as bot:
        data = command(bot, "player.login", player="one", credential="debug:e2-" + label)["data"]
        check(data["roleId"] > 0 and data["sessionId"] > 0, str(data))
        command(bot, "exit")
    check(bot.returncode == 0, "玩家退出失败")
    return data


def verify_case(bundle, work, case):
    run = work / case
    topology = "lobby" if case == "lobby" else "battle"
    args = [bundle / "clusterctl", "up", "--archive", bundle / "program.tar.gz",
            "--topology-file", Path(__file__).resolve().parents[1] / "topologies" / (topology + ".json"), "--run-dir", run]
    env = os.environ.copy()
    if case == "partial":
        # 模拟战斗密钥工具故障；大厅进程已启动，生产工具无需注入故障开关。
        shim = work / "bin"
        shim.mkdir()
        (shim / "openssl").write_text("#!/bin/sh\nexit 23\n")
        (shim / "openssl").chmod(0o755)
        env["PATH"] = str(shim) + ":" + env["PATH"]
    observed = {}
    with process(args, work, work / (case + "-env.log"), env) as owner:
        if case == "partial":
            check(owner.wait(timeout=180) != 0, "部分启动失败应返回非零")
            check(not owner.stdout.read(), "部分启动失败却对外发布就绪")
        else:
            ready = read(owner, 180)
            expected = {"login", "gate", "game"} | ({"arena"} if case == "battle" else set())
            check(ready["type"] == "ready" and set(ready["nodes"]) == expected, "就绪拓扑错误")
            check(("battleConfig" in ready["nodes"].get("arena", {})) == (case == "battle"), "拓扑公钥配置错误")
            if case == "battle":
                pid = ready["nodes"]["arena"]["pid"]
                sockets = subprocess.check_output(["lsof", "-nP", "-a", "-p", str(pid), "-iUDP", "-Fn"],
                                                  text=True, timeout=10)
                lines = [line[1:] for line in sockets.splitlines() if line.startswith("n127.0.0.1:")]
                check(ready["nodes"]["arena"]["kcpEndpoint"] in lines, "Pvp node 未持有所报告的 UDP 端点")
                observed["pvpUdp"] = lines
            observed["login"] = login(bundle, ready, work, case)
            if case == "lobby":
                reply = command(owner, "restart", node="gate")
                old, new = reply["old"], reply["new"]
                check(old["pid"] == ready["nodes"]["gate"]["pid"] and old["exitCode"] == 0, "Gate 退出异常")
                check_replacement(old, new)
                for node in ("login", "game"):
                    os.kill(ready["nodes"][node]["pid"], 0)
                observed["afterRestart"] = login(bundle, ready, work, "after-restart")
                command(owner, "stop")
            # battle 直接关闭 stdin，验证持有方离开也会释放环境。
    report = json.loads((run / "environment.json").read_text())
    expected_nodes = {"login", "gate", "game"} | ({"arena"} if case == "battle" else set())
    check({n["node"] for n in report["nodes"]} == expected_nodes, "实际启动节点集合不一致")
    if case == "partial":
        check(report["status"] == "failed" and "23" in report["error"], str(report.get("error")))
    else:
        check(owner.returncode == 0 and report["status"] == "stopped", "正常环境退出失败")
    for record in report["nodes"]:
        check(record["exitCode"] == 0, str(record))
        try:
            os.kill(record["pid"], 0)
        except ProcessLookupError:
            continue
        raise RuntimeError(f'节点 PID 仍存在 {record["pid"]}')
    containers = report["containers"]
    check(set(containers) == {"redis", "mongo", "etcd", "nats"}, "容器集合不全")
    remaining = subprocess.check_output(["docker", "ps", "-aq", "--no-trunc"], text=True).splitlines()
    for container in containers.values():
        check(container["stopped"] and container["id"] not in remaining, "本轮容器仍存在")
    return dict(case=case, observations=observed, environment=report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("work", type=Path, help="新的验收目录")
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text())
    work = args.work.resolve()
    work.mkdir(mode=0o700)
    bundle = args.bundle.resolve()
    for name in ("program.tar.gz", "txbot", "clusterctl"):
        with (bundle / name).open("rb") as f:
            check(hashlib.file_digest(f, "sha256").hexdigest() == manifest["artifacts"][name]["sha256"], name)
    results = []
    for case in ("lobby", "battle", "partial"):
        results.append(verify_case(bundle, work, case))
        (work / "results.json").write_text(json.dumps(results, indent=2) + "\n")
        print(case + " 通过", flush=True)


if __name__ == "__main__":
    main()

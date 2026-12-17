"""复用交付的 Compose 目录，从 Grafana 数据源回查本轮真实 Fusion 样本。"""
from contextlib import contextmanager
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
from urllib.parse import urlencode, urlsplit
from urllib.request import build_opener, ProxyHandler
from uuid import uuid4

from tools.player import until
from tools.verify import sha, verified_artifact


def configure(directory, games, queue):
    # 独立副本仅改监听端口、抓取地址与目标标签，保留原面板、规则及 15 秒采集周期。
    compose = directory / "compose.yml"
    compose.write_text(compose.read_text().replace("127.0.0.1:3000:3000", "127.0.0.1::3000")
                       .replace("127.0.0.1:9090:9090", "127.0.0.1::9090"))
    config = directory / "prometheus/prometheus.yml"
    config.write_text(config.read_text().replace('["host.docker.internal:19200"]', json.dumps(games))
                      .replace('tx_gate: "true"', 'tx_gate: "false"').replace("env: debug", "env: test"))
    targets = directory / "prometheus/fusion-save.yml"
    targets.write_text(targets.read_text().replace("targets: []", "targets: " + json.dumps([queue]))
                       .replace("env: debug", "env: test"))


@contextmanager
def monitor(inputs, source, nodes, work):
    binary, digest = verified_artifact(inputs, "fusion-save")
    directory = shutil.copytree(Path(source), work / "monitoring")
    project = "txgame-st11-" + uuid4().hex
    config = work / "environment/program/assets/test/app.yml"
    log = work / "fusion-save.log"
    evidence = dict(project=project, exporterSHA256=digest)
    http = build_opener(ProxyHandler({}))

    def compose(*args):
        return subprocess.check_output(["docker", "compose", "-p", project, *args], cwd=directory, text=True).strip()

    def get(path):
        with http.open(f"http://{grafana}/api/{path}", timeout=4) as response:
            return json.load(response)

    def wait(stage):
        # 同一次查询核对工具与两个进程，停机必须有抓取失败样本，不能用缺失的时间序列代替。
        expr = '{env="test",cluster="local",__name__=~"up|tx_fusion_source_available|tx_fusion_save_.*"}'
        if stage == "redisStopped":
            # 范围向量返回真实抓取时刻，重复查询同一次抓取不能证明采集器连续失败。
            expr = '{env="test",cluster="local",__name__=~"up|tx_fusion_save_queue_.*"}[4m]'
        path = "datasources/proxy/uid/tx-prometheus/api/v1/query?" + urlencode({"query": expr})

        def read(_):
            samples = get(path)["data"]["result"]
            if stage == "redisStopped":
                evidence[stage] = stopped_rows(samples, targets)
                return evidence[stage]
            result = {name: {} for name in targets.values()}
            for row in samples:
                m = row["metric"]
                name = targets[m["instance"]]
                key = m["__name__"].removeprefix("tx_fusion_")
                if "result" in m:
                    key += "." + m["result"]
                result[name][key] = float(row["value"][1])
            evidence[stage] = result
            return result

        timeout, interval = (220, 15) if stage == "redisStopped" else (110, 2)
        until(read, lambda rows: matches(stage, rows), deadline=time.monotonic() + timeout, interval=interval)
        print("Fusion 监控通过", stage, time.strftime("%H:%M:%S"), flush=True)

    with log.open("w") as stream, subprocess.Popen(
            [binary, "-config", config, "-listen", "127.0.0.1:0"], cwd=work, stderr=stream) as proc:
        try:
            port = until(lambda _: re.search(r"127\.0\.0\.1:(\d+)/metrics", log.read_text()), bool).group(1)
            queue = "host.docker.internal:" + port
            games = {f'host.docker.internal:{urlsplit(nodes[n]["metricsUrl"]).port}': n
                     for n in ("first-game", "second-game")}
            targets = {**games, queue: "queue"}
            configure(directory, list(games), queue)
            evidence["deployment"] = {str(p.relative_to(directory)): sha(p) for p in directory.rglob("*") if p.is_file()}
            try:
                compose("up", "-d", "--pull", "never", "--wait", "--wait-timeout", "60")
                grafana = compose("port", "grafana", "3000")
                dashboard = get("dashboards/uid/txgame-application")["dashboard"]
                assert dashboard["panels"] == json.loads((directory / "grafana/application.json").read_text())["panels"]
                evidence["dashboard"] = dashboard["uid"]
                wait("scheduled")
                yield wait
                if "settled" in evidence:
                    wait("redisStopped")
            finally:
                compose("down", "--volumes")
        finally:
            proc.terminate()
            evidence["exitCode"] = proc.wait(timeout=10)
            (work / "fusion-monitor.json").write_text(json.dumps(evidence, indent=2) + "\n")
        assert proc.returncode == 0


def stopped_rows(samples, targets):
    """按采集器实际抓取时刻复原快照。两台 Game 各自取最新的 up。"""
    rows = {name: {} for name in targets.values()}
    history = {}
    fresh = time.time() - 30
    for row in samples:
        metric = row["metric"]
        name = targets[metric["instance"]]
        key = metric["__name__"].removeprefix("tx_fusion_")
        if name == "queue":
            for ts, value in row["values"]:
                history.setdefault(ts, {})[key] = float(value)
        elif key == "up":
            ts, value = row["values"][-1]
            if ts >= fresh:
                rows[name]["up"] = float(value)
    rows["queueHistory"] = sorted(history.items())
    if rows["queueHistory"]:
        ts, latest = rows["queueHistory"][-1]
        if ts >= fresh:
            rows["queue"] = latest
    return rows


def failed_polls(history):
    # 结算后到停 Redis 前可能还有一次成功采集，用撤下读数前最后一份完整快照作基准。
    last = None
    for i, (_, sample) in enumerate(history):
        if sample.get("up") == 1 and all(k in sample for k in QUEUE_FIELDS):
            last = i
    if last is None or last + 1 == len(history):
        return False
    success = history[last][1].get(LAST_SUCCESS, 0)
    failed = history[last + 1:]
    # 采集周期 60 秒，单次检查最多 30 秒。跨过下一轮检查，且每次抓取均应在线。
    if success <= 0 or failed[-1][0] - failed[0][0] < 90:
        return False
    previous = history[last][0]
    for ts, sample in failed:
        if (ts - previous > 30 or sample.get("up") != 1 or sample.get(LAST_SUCCESS) != success or
                any(k in sample for k in QUEUE_FIELDS)):
            return False
        previous = ts
    return True


def matches(stage, rows):
    a, b, queue = rows["first-game"], rows["second-game"], rows["queue"]
    if queue.get("up") != 1 or not queue.get(LAST_SUCCESS):
        return False
    if stage == "redisStopped":
        return a.get("up") == b.get("up") == 0 and failed_polls(rows.get("queueHistory", ()))
    if time.time() - queue[LAST_SUCCESS] > 120:
        return False
    if [queue.get(k) for k in QUEUE_FIELDS] != [int(stage != "settled"), 0, 0]:
        return False
    if stage == "scheduled":
        return a.get("up") == a.get("source_available") == 1 and a.get("save_publish_pending") == 0
    if a.get("up") != 0 or "source_available" in a or b.get("up") != 1 or b.get("source_available") != 1:
        return False
    finished = int(stage == "settled")
    return (b.get("save_inflight") == 0 and b.get("save_claimed_total") ==
            b.get("save_confirm_total.confirmed") == b.get("save_settlements_total.complete") == finished)


QUEUE_FIELDS = ("save_queue_pending", "save_queue_overdue", "save_queue_oldest_overdue_seconds")
LAST_SUCCESS = "save_queue_last_success_timestamp_seconds"

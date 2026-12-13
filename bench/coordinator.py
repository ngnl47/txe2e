"""本机和跨机共用的计划、窗口与验收判定。高频发流和分片统计由 txbench 执行。"""
from collections import Counter
from datetime import datetime, timezone
import json
import time

from tools.lobby import metrics


def write(path, value):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    temp.replace(path)


def make_manifest(target, run_id, login_url, server_id, sessions, seconds, down_rate, shard_names, build):
    if not shard_names or sessions < len(shard_names):
        raise ValueError("会话数不能少于分片数")
    size, extra = divmod(sessions, len(shard_names))
    shards = [dict(ID=name, First=i*size + min(i, extra), Count=size + int(i < extra))
              for i, name in enumerate(shard_names)]
    scenario = {20: "txbench-pong-v1", 50: "txbench-alternate-v1"}[down_rate]
    return dict(Version=1, Target=target, RunID=run_id, AccountPrefix="debug:" + run_id,
                LoginURL=login_url, ServerID=server_id, Sessions=sessions, Seconds=seconds,
                UpRate=20, DownRate=down_rate, MaxPending=8, TimeoutMS=10000, CleanupMS=10000,
                BufferBytes=1 << 20, Build=dict(build, Scenario=scenario), Shards=shards)


def shard_argv(binary, plan, sid, ramp):
    args = [binary, "run", "--manifest", "run.json", "--shard", sid, "--ready-file", sid + ".ready.json",
            "--release-file", "release.json", "--result-file", sid + ".result.json", "--ramp-interval", ramp]
    if plan["Target"] == "managed":
        args.append("--evidence-barrier")
    return args


def new_evidence(target, run_id, sessions, seconds, down_rate):
    # 即使环境或首台宿主启动失败，也能区分原定负载与未知的实发量。
    return dict(status="failed", target=target, runID=run_id, problems=[],
                plannedUp=sessions * seconds * 20, plannedDown=sessions * seconds * down_rate,
                serverEvidence=dict(status="unverified" if target == "managed" else "not-collected"))


def closed_counts(rows):
    if not rows:
        raise ValueError("缺少分片结算")
    for row in rows:
        if (row["AckSubmitted"] is not True or row["Sent"] <= 0 or row["Completed"] != row["Sent"]
                or row["ExpectedDown"] < row["Sent"]
                or row["ExpectedDown"] != row["ReceivedDown"] or row["Invalid"] or row["Pending"]):
            raise ValueError("已发请求未严格闭合，无法证明零丢失")
    return sum(row["ExpectedDown"] for row in rows)


def gate_snapshot(gates, capture, phase, sessions):
    if not gates or sessions % len(gates):
        raise ValueError("托管场景需要会话均分到各 Gate")
    rows = {gid: metrics(capture(gid, phase), publishing=True) for gid in gates}
    for gid, row in rows.items():
        if row["sessions"] != sessions // len(gates):
            raise ValueError(f"{gid} 活动 SID 数不符，不能用清理会话代替 Ack 裁剪")
        if row["errors"] or row["reclaimed"]:
            raise ValueError(f"{gid} 出现发布错误或水位回收")
    return rows


def coordinate(plan, evidence, start_mono, wait_row, release, gates, capture, permit):
    """使用 Go 分片发布的规范化清单摘要。所有阶段共用同一个窗口，不因迟到而顺延。"""
    managed = plan["Target"] == "managed"
    ids = [s["ID"] for s in plan["Shards"]]
    token = dict(RunID=plan["RunID"])
    for shard in plan["Shards"]:
        sid = shard["ID"]
        row = wait_row(sid, sid + ".ready.json", start_mono)
        token.setdefault("ManifestSHA256", row["ManifestSHA256"])
        if (row["RunID"] != token["RunID"] or not token["ManifestSHA256"]
                or row["ManifestSHA256"] != token["ManifestSHA256"]
                or row["ShardID"] != sid or row["Sessions"] != shard["Count"]):
            raise ValueError(f"{sid} 的 Ready 身份与计划不符")
    evidence["manifestSHA256"] = token["ManifestSHA256"]
    if managed:
        proof = evidence["serverEvidence"]
        endpoints = {gid: node["wsUrl"] for gid, node in gates.items()}
        if len(set(endpoints.values())) != len(gates):
            raise ValueError("Gate 接入地址重复")
        before = gate_snapshot(gates, capture, "baseline", plan["Sessions"])
        evidence["gateMailboxBaseline"] = before
        proof["gateSessions"] = {endpoints[g]: row["sessions"] for g, row in before.items()}
    if time.monotonic() >= start_mono:
        raise TimeoutError("统一窗口前未完成准备，禁止迟到放行")
    release(token)
    evidence["releasedAt"] = datetime.now(timezone.utc).isoformat()
    if not managed:
        return

    end = start_mono + plan["Seconds"]
    settled = proof["settled"] = []
    received = Counter()
    for shard in plan["Shards"]:
        sid = shard["ID"]
        row = wait_row(sid, sid + ".result.json.settled.json", end + 20)
        if row["ShardID"] != sid or any(row[k] != v for k, v in token.items()):
            raise ValueError(f"{sid} 的结算证据身份不符")
        settled.append(row)
        if (row["Sent"] > shard["Count"] * plan["Seconds"] * plan["UpRate"]
                or sum(row["ReceivedByGate"].values()) != row["ReceivedDown"]
                or any(n < 0 for n in row["ReceivedByGate"].values())):
            raise ValueError(f"{sid} 的结算量与计划或逐 Gate 实收不符")
        received.update(row["ReceivedByGate"])
    expected = closed_counts(settled)
    # 分片只等到窗口结束后 60 秒。给发送关闭许可及网络传输保留余量。
    deadline = min(time.monotonic() + 15, end + 50)
    index = 0
    while True:
        after = gate_snapshot(gates, capture, f"final-{index}", plan["Sessions"])
        evidence["gateMailboxFinal"] = after
        if time.monotonic() >= deadline:
            raise TimeoutError("最后 Ack 取证超时")
        if all(r["messages"] == r["bytes"] == r["charged"] == 0 for r in after.values()):
            break
        index += 1
        time.sleep(.2)
    deltas = {endpoints[g]: after[g]["published"] - before[g]["published"] for g in gates}
    proof["publishedByGate"] = deltas
    if deltas != dict(received):
        raise ValueError("逐 Gate 发布增量与客户端实收不符")
    for sid in ids:
        permit(sid, token)
    proof.update(status="captured", published=expected, scope="已发请求闭合与 SID 邮箱裁剪")


def verify_settlement(proof, summary):
    """逐片校对保持在线时的结算与退出后的汇总，避免不同分片的偏差正好抵消。"""
    settled = {r["ShardID"]: (r["Sent"], r["ReceivedDown"]) for r in proof["settled"]}
    final = {r["ID"]: (r["Success"], r["Down"]) for r in summary["Shards"]}
    sent = sum(up for up, _ in settled.values())
    if (settled != final or summary["NetworkStarted"] != sent or summary["CompletedUp"] != sent
            or summary["ExpectedDown"] != proof["published"] or summary["CompletedDown"] != proof["published"]):
        return "分片最终汇总与关闭前的结算及 Gate 发布证据不符"
    if summary["Gates"] != proof["gateSessions"]:
        return "分片实际接入端点或数量与 Gate 基线不符"


def summarize(output, plan, evidence, results, execute):
    """只给副本补入进程实际退出码。坏片单独记错，由同包 Go 汇总保留全量计划分母。"""
    problems = evidence["problems"]
    files = []
    online = {}
    mismatch = []
    for shard in plan["Shards"]:
        sid = shard["ID"]
        try:
            path, exit_code = results[sid]
            data = json.loads(path.read_bytes())
            if not isinstance(data, dict) or data.get("Shard") != shard:
                raise ValueError("结果与进程所属分片不符")
            if "manifestSHA256" in evidence and data.get("ManifestSHA256") != evidence["manifestSHA256"]:
                mismatch.append(sid)
            if plan["Target"] == "managed" and isinstance(data.get("Traffic"), dict):
                online[sid] = data["Traffic"].get("OnlineAtPermit")
            data["ExitCode"] = exit_code
            observed = output / (sid + ".observed.json")
            write(observed, data)
            files.append(observed)
            if exit_code != 0:
                problems.append(f"{sid} 未正常退出，退出码 {exit_code}")
        except (KeyError, OSError, ValueError) as exc:
            problems.append(f"{sid} 缺片或结果损坏 {exc}")

    result = execute(files)
    (output / "summary.json").write_text(result.stdout)
    (output / "summary.stderr").write_text(result.stderr)
    evidence["summaryExitCode"] = result.returncode
    summary = json.loads(result.stdout)
    if summary["RunID"] != plan["RunID"]:
        raise ValueError("汇总不属于本轮")
    if mismatch:
        problems.append(f"分片结果与 Ready 清单摘要不符 {mismatch}")
    if summary["PlannedUp"] != evidence["plannedUp"] or summary["PlannedDown"] != evidence["plannedDown"]:
        problems.append("汇总分母与本轮完整计划不符")
    evidence.update(clientPassed=summary["ClientPassed"], loadSatisfied=summary["LoadSatisfied"])
    if result.returncode != 0 or not summary["ClientPassed"]:
        problems.append("分片汇总或客户端阈值未通过")
    if not summary["LoadSatisfied"]:
        problems.append("发生器未供足计划，不能认定达到目标负载")
    if plan["Target"] == "managed":
        proof = evidence["serverEvidence"]
        proof["onlineAtPermit"] = online
        if proof["status"] != "captured":
            problems.append("未取得完整的服务端证据")
        else:
            issue = verify_settlement(proof, summary)
            if issue:
                problems.append(issue)
            intact = online == {s["ID"]: s["Count"] for s in plan["Shards"]}
            if not intact:
                problems.append("关闭许可时缺少完整的角色在线证据")
            proof["status"] = "passed" if intact and not issue and not mismatch else "failed"
    if not problems:
        evidence["status"] = "passed"

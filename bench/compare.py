"""按实际顺序读取九个本机托管目录，只做离线比较，不重跑、补轮或替换失败轮。"""
import argparse
from datetime import datetime
import json
from pathlib import Path
from statistics import median

from bench.observation import FILES
from tools.prepare import digest


ORDER = "ABCBCACAB"


def distribution(values):
    stats = dict(values=values)
    if None not in values:
        stats.update(median=median(values), minimum=min(values), maximum=max(values))
    return stats


def paired(pair, key, base, other):
    changes = [y-x for x, y in zip(base, other)]
    result = dict(difference=distribution(changes))
    latency = key.endswith("P99US")
    if not latency:
        result["ratio"] = distribution([change/x if x else None for change, x in zip(changes, base)])
    if pair == "C/B" or key not in ("cpuUS", "allocBytes", "ResponseP99US"):
        return result

    # 建议预算只对同一区组的 A 生效。用绝对差比较，避免在比例边界引入减一误差。
    if latency:
        rate, floor = (.1, 500) if pair == "B/A" else (.15, 1000)
    else:
        rate, floor = (.05 if pair == "B/A" else .1), 0
    result["baselineRange"] = spread = max(base) - min(base)
    result["baselineTolerance"] = tolerance = max(floor, median(base)*rate)
    result["exceeded"] = exceeded = [i+1 for i, (x, d) in enumerate(zip(base, changes)) if d > max(floor, x*rate)]
    if not latency and 0 in base:
        result["budget"] = "unavailable"
    elif spread > tolerance:
        result["budget"] = "review"
    elif len(exceeded) >= 2:
        result["budget"] = "investigate"
    else:
        result["budget"] = "review" if exceeded else "within"
    return result


def read_round(path, row):
    def read(name):
        return json.loads((path / name).read_bytes())

    obs = read("observation.json")
    evidence = read("evidence.json")
    row.update(runID=obs["runID"], group=obs["group"], status=obs["status"], problems=obs["problems"],
               plannedUp=evidence.get("plannedUp"), plannedDown=evidence.get("plannedDown"))
    if (obs["status"] != "passed" or evidence["status"] != "passed"
            or evidence["serverEvidence"]["status"] != "passed"):
        raise ValueError("托管或开销证据未通过")
    plan = read("run.json")
    summary = read("summary.json")
    environment = read("environment/environment.json")
    if (not summary["ClientPassed"] or not summary["LoadSatisfied"] or plan["Target"] != "managed"
            or not (plan["RunID"] == summary["RunID"] == evidence["runID"] == obs["runID"])
            or not (obs["environmentRunId"] == evidence["environmentRunId"] == environment["runId"])
            or not obs["manifestSHA256"] or obs["manifestSHA256"] != evidence["manifestSHA256"]
            or obs["files"] != {name: digest(path / name) for name in FILES}):
        raise ValueError("运行身份、清单摘要或原始结果不符")
    seconds = plan["Seconds"]
    values = dict(obs["costs"], upPerSecond=summary["InWindow"]/seconds,
                  downPerSecond=summary["DownInWindow"]/seconds)
    for key in ("Response", "PlannedResponse", "Schedule", "Send"):
        values[key+"P99US"] = summary["Latency"][key]["p99Us"]
    counts = {key: summary[key] for key in ("NetworkStarted", "PlannedUp", "CompletedUp", "ExpectedDown",
                                            "CompletedDown", "InWindow", "DownInWindow", "InCleanup", "DownInCleanup")}
    row.update(start=plan["Start"], values=values, counts=counts, trace=obs["trace"])
    return dict(plan={k: v for k, v in plan.items() if k not in ("RunID", "AccountPrefix", "Start", "LoginURL")},
                host=obs["host"], python=obs["python"], runtime={k: p["runtime"] for k, p in obs["processes"].items()},
                images={k: container["image"] for k, container in environment["containers"].items()},
                manifest=obs["files"]["manifest.json"], topology=obs["files"]["topology.json"],
                ramp=obs["ramp"], prepareSeconds=obs["prepareSeconds"])


def compare(paths):
    result = dict(rounds=[], problems=[], provisionalBudget=True)
    problems = result["problems"]
    if len(paths) != len(ORDER):
        problems.append("需要按 ABC、BCA、CAB 顺序提供九个目录")
    seen = set()
    previous = None
    for i, path in enumerate(paths):
        row = dict(directory=str(path))
        result["rounds"].append(row)
        try:
            settings = read_round(path, row)
            start = datetime.fromisoformat(row["start"])
            if row["runID"] in seen or (previous and start <= previous) or row["group"] != ORDER[i:i+1]:
                raise ValueError("重复轮次或顺序不符")
            seen.add(row["runID"])
            previous = start
            if settings != result.setdefault("settings", settings):
                raise ValueError("制品、负载、拓扑或运行参数不一致")
        except (ValueError, OSError, KeyError, TypeError) as exc:
            problems.append(f"{path} {exc}")
    if problems:
        return result

    groups = {g: [row["values"] for row in result["rounds"] if row["group"] == g] for g in "ABC"}
    result["pairs"] = {}
    for pair in ("B/A", "C/A", "C/B"):
        result["pairs"][pair] = {
            key: paired(pair, key, [v[key] for v in groups[pair[-1]]], [v[key] for v in groups[pair[0]]])
            for key in groups["A"][0]}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", nargs="+", type=Path)
    report = compare(parser.parse_args().directories)
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    raise SystemExit(int(bool(report["problems"])))

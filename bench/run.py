"""显式运行有限大厅压测。pytest 不会启动此入口。"""
import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import signal
import sys
from urllib.parse import urlsplit
import uuid

from bench import local, remote


def seconds(value):
    return int(value.removesuffix("s"))


def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--target", choices=("managed", "external"), required=True)
    parser.add_argument("--bundle", type=Path, default=Path("artifacts/bench"))
    parser.add_argument("--output", type=Path, help="新的运行目录，默认位于 runs 下")
    parser.add_argument("--login", action="append", help="external 的唯一 Login HTTP 根地址")
    parser.add_argument("--server", type=int, default=1001)
    parser.add_argument("--sessions", type=int, required=True)
    parser.add_argument("--duration", type=seconds, required=True, help="正式窗口，例如 120s")
    parser.add_argument("--up-rate", type=int, choices=[20], default=20)
    parser.add_argument("--down-rate", type=int, choices=[20, 50], default=20)
    parser.add_argument("--shards", type=int, help="本机分片数，默认 1")
    parser.add_argument("--ramp-ms", type=int, help="每个分片逐会话接入的间隔毫秒数")
    parser.add_argument("--prepare-seconds", type=int, help="就绪准备期限，跨机默认 180 秒")
    placement = parser.add_mutually_exclusive_group()
    placement.add_argument("--topology", type=Path, help="托管本机拓扑，默认 topologies/lobby.json")
    placement.add_argument("--inventory", type=Path, help="托管 Linux 跨机部署声明")
    parser.add_argument("--prepare-only", action="store_true", help="只生成跨机部署目录，不建立 SSH 连接")
    parser.add_argument("--observation", choices=("A", "B", "C"), help="本机托管观测开销对照组")
    args = parser.parse_args(argv)
    if args.observation and (args.target != "managed" or args.inventory):
        parser.error("--observation 仅支持本机 managed")
    if args.target == "external":
        if args.topology or args.inventory or len(args.login or []) != 1:
            parser.error("external 只接受一个 --login，不能托管集群")
        args.login, = args.login
        url = urlsplit(args.login)
        if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
                or url.query or url.fragment or "," in url.netloc):
            parser.error("--login 需要单个 HTTP 或 HTTPS 地址")
    elif args.login:
        parser.error("managed 从本轮环境取得 Login")
    if args.sessions < 1 or args.server < 1 or not 1 <= args.duration <= 1000000:
        parser.error("会话数和区服必须为正，正式窗口为 1～1000000 秒")
    if args.inventory and args.shards is not None:
        parser.error("跨机分片由 inventory 声明")
    if not args.inventory and args.prepare_only:
        parser.error("--prepare-only 仅用于跨机准备")
    if args.shards is None:
        args.shards = 1
    if not 1 <= args.shards <= args.sessions:
        parser.error("本机分片数应在 1 与会话数之间")
    # IDE 调试环境按来源 IP 限速，各本机分片共用这一额度。
    if args.ramp_ms is None:
        args.ramp_ms = 120 * args.shards if args.target == "external" else 25
    args.ramp = f"{args.ramp_ms}ms"
    if args.prepare_seconds is None:
        per_shard = math.ceil(args.sessions / args.shards)
        args.prepare_seconds = 180 if args.inventory else 15 + math.ceil(per_shard * args.ramp_ms / 1000)
    if args.prepare_seconds < 1 or args.ramp_ms < 0:
        parser.error("准备期限需为正，接入间隔不能为负")
    if args.target == "managed" and not args.inventory and not args.topology:
        args.topology = Path(__file__).resolve().parents[1] / "topologies/lobby.json"
    args.run_id = "txbench-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S-") + uuid.uuid4().hex[:8]
    args.output = args.output or Path("runs") / args.run_id
    return args


def main(argv):
    report = None
    if argv[:1] == ["--remote-run"]:
        if len(argv) != 2:
            raise SystemExit("--remote-run 只能指定一个已准备的跨机目录")
        output = Path(argv[1])
        result = remote.run(output)
    else:
        args = parse(argv)
        output = args.output
        if args.inventory:
            remote.prepare(json.loads(args.inventory.read_bytes()), args.bundle, output, args.sessions,
                           args.duration, args.prepare_seconds, args.down_rate, args.server, args.ramp,
                           run_id=args.run_id)
            if args.prepare_only:
                print("跨机目录已准备，尚未连接宿主", output)
                return 0
            result = remote.run(output)
        else:
            result, report = local.run(args)
    print(result["status"], output / "evidence.json", *result["problems"], sep="\n")
    if report:
        print(report["status"], output / "observation.json", *report["problems"], sep="\n")
        if report["status"] != "passed":
            return 1
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    def interrupted(*_):
        raise InterruptedError("编排收到终止信号")
    signal.signal(signal.SIGTERM, interrupted)
    sys.exit(main(sys.argv[1:]))

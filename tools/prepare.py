"""在构建机调用生产工程的交付入口，成功后发布一个带清单的新目录。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import sys


def output(cmd, cwd):
    return subprocess.check_output(cmd, cwd=cwd, text=True).strip()


def revision(repo):
    return {"commit": output(["git", "rev-parse", "HEAD"], repo),
            "dirty": bool(output(["git", "status", "--porcelain"], repo))}


def local_dependencies(go, cwd):
    modules = json.loads(output([go, "mod", "edit", "-json"], cwd))
    deps = {}
    for item in modules.get("Replace") or []:
        path = item["New"]["Path"]
        if not item["New"].get("Version"):
            root = output(["git", "rev-parse", "--show-toplevel"], cwd / path)
            if Path(root).name not in deps:
                deps[Path(root).name] = revision(root)
    return deps


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def receive_game(game, directory, names, platform, sched_release=False):
    """向生产方请求本轮所需制品，逐项核验后保留其原始构建信息。"""
    cmd = [sys.executable, game / "cmd/package-acceptance.py", "--output", directory]
    for name in names:
        cmd.extend(["--artifact", name])
    if sched_release:
        fixtures = Path(__file__).resolve().parent / "fixtures"
        for label in ("a", "b"):
            cmd.extend([f"--sched-{label}", fixtures / f"sched-{label}.go.txt"])
    subprocess.run(cmd, check=True)
    manifest = json.loads((directory / "manifest.json").read_bytes())
    if manifest["platform"] != platform:
        raise ValueError("txgame 制品平台与本轮平台不一致")
    entries = manifest["artifacts"]
    files = {path.name for path in directory.iterdir()}
    if set(entries) != set(names) or files != {"manifest.json", *names}:
        raise ValueError("txgame 交付清单与本轮制品请求不一致")
    for name, entry in entries.items():
        if entry["path"] != name or digest(directory / name) != entry["sha256"]:
            raise ValueError("txgame 交付路径或摘要不符：" + name)
    return entries


def prepare(game, bot, dest, sched_release=False, *, bench=False):
    bot, dest = bot.resolve(), dest.absolute()
    if not bench and not game:
        raise ValueError("普通验收需要 txgame")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        raise FileExistsError(dest)
    go = os.environ.get("GO_BIN", "go")
    goenv = json.loads(output([go, "env", "-json", "GOOS", "GOARCH", "GOVERSION"], bot))
    platform = goenv["GOOS"] + "/" + goenv["GOARCH"]
    names = ["program.tar.gz", "clusterctl", "sched-probe", "account-observe", "packet-config", "txctl", "fusion-save"]
    if bench:
        names = ["program-bench.tar.gz", "clusterctl"]
    elif sched_release:
        names.append("program-b.tar.gz")
    with tempfile.TemporaryDirectory(dir=dest.parent) as temporary:
        stage = Path(temporary) / "bundle"
        artifacts = receive_game(game.resolve(), stage, names, platform, sched_release) if game else {}
        manifest = dict(platform=platform, artifacts=artifacts)
        client = "txbench" if bench else "txbot"
        flags = ["--bench"] if bench else []
        subprocess.run([bot / "tools/package-player.sh", *flags, stage / client], check=True)
        artifacts[client] = dict(revision(bot), project="txbot", path=client,
                                 sha256=digest(stage / client), go=goenv["GOVERSION"],
                                 localDependencies=local_dependencies(go, bot))
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        stage.rename(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("txbot", "output"):
        parser.add_argument("--" + flag, required=True, type=Path)
    parser.add_argument("--txgame", type=Path, help="仅外部压测可省略")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--sched-release", action="store_true", help="交付两份含 A/B 调度声明的 test 服务包")
    mode.add_argument("--bench", action="store_true", help="交付 txbench，提供 txgame 时包含托管诊断包与环境工具")
    args = parser.parse_args()
    if not args.bench and not args.txgame:
        parser.error("普通验收需要 --txgame")
    prepare(args.txgame, args.txbot, args.output, args.sched_release, bench=args.bench)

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


def prepare(game, bot, dest, client=None, sched_release=False):
    game, bot, dest = game.resolve(), bot.resolve(), dest.absolute()
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        raise FileExistsError(dest)
    go = os.environ.get("GO_BIN", "go")
    goenv = json.loads(output([go, "env", "-json", "GOOS", "GOARCH", "GOVERSION"], bot))
    platform = goenv["GOOS"] + "/" + goenv["GOARCH"]
    names = ["program.tar.gz", "clusterctl", "sched-probe"]
    if sched_release:
        names.append("program-b.tar.gz")
    if client:
        names.extend(["account-observe", "packet-config", "txctl"])
    with tempfile.TemporaryDirectory(dir=dest.parent) as temporary:
        stage = Path(temporary) / "bundle"
        artifacts = receive_game(game, stage, names, platform, sched_release)
        manifest = dict(platform=platform, artifacts=artifacts)
        subprocess.run([bot / "tools/package-player.sh", stage / "txbot"], check=True)
        artifacts["txbot"] = dict(revision(bot), project="txbot", path="txbot",
                                  sha256=digest(stage / "txbot"), go=goenv["GOVERSION"],
                                  localDependencies=local_dependencies(go, bot))
        if client:
            client = client.resolve()
            for name, source in (("dual-gate.mjs", "due-transports.ts"), ("account-access.mjs", "account-access.ts")):
                subprocess.run([client / "node_modules/.bin/esbuild", "src/cli/" + source,
                                "--bundle", "--platform=node", "--format=esm", "--outfile=" + str(stage / name)],
                               cwd=client, check=True)
                manifest["artifacts"][name] = dict(revision(client), project="txclient", path=name,
                                                   node=output(["node", "--version"], client),
                                                   sha256=digest(stage / name))
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        stage.rename(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("txgame", "txbot", "output"):
        parser.add_argument("--" + flag, required=True, type=Path)
    parser.add_argument("--txclient", type=Path, help="为双 Gate 和账号验收交付观察工具")
    parser.add_argument("--sched-release", action="store_true", help="交付两份含 A/B 调度声明的 test 服务包")
    args = parser.parse_args()
    prepare(args.txgame, args.txbot, args.output, args.txclient, args.sched_release)

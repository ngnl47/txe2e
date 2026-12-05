"""基于选定普通包准备场景制品，校验摘要后整体发布。"""
import argparse
import json
import platform
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

from prepare import digest, output, receive_game, revision


def write_snapshot(stage, name, snapshot, origin):
    (snapshot / "source-archive.sha256").write_text(origin + "\n")
    with tarfile.open(stage / name, "w:gz") as archive:
        for path in sorted(snapshot.iterdir()):
            archive.add(path, arcname=path.name)
    version = json.loads((snapshot / "beijing/manifest.json").read_text())["version"]
    return dict(sourceArchiveSHA256=origin, version=version)


def prepare_bundle(game, client, base, selected, dest, tools, build, player, entrypoint):
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        raise FileExistsError(dest)
    source = json.loads(selected.read_bytes())
    machine = platform.machine()
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(machine, machine)
    target = platform.system().lower() + "/" + arch
    if source["platform"] != target:
        raise ValueError("选定制品与本机构建平台不一致")
    with tempfile.TemporaryDirectory(dir=dest.parent) as temporary:
        work = Path(temporary)
        stage = work / "bundle"
        stage.mkdir()
        artifacts = {}
        for name in ("program.tar.gz", "txbot"):
            entry = source["artifacts"][name]
            shutil.copy2(base / name, stage / name)
            if entry["path"] != name or entry["sha256"] != digest(stage / name):
                raise ValueError("原制品摘要与选定清单不符：" + name)
            artifacts[name] = entry

        producer = work / "txgame"
        entries = receive_game(game, producer, ["clusterctl", *tools], target)
        for name, entry in entries.items():
            if name != "merge-snapshot":
                (producer / name).rename(stage / name)
                artifacts[name] = entry
        game_meta = {key: entries["clusterctl"][key] for key in ("project", "commit", "dirty")}

        def record(name, meta):
            artifacts[name] = dict(meta, path=name, sha256=digest(stage / name))

        with tarfile.open(stage / "program.tar.gz") as archive:
            archive.extractall(work, filter="data")
        build(work, stage, artifacts["program.tar.gz"]["sha256"], game_meta, record)
        subprocess.run([client / "node_modules/.bin/esbuild", "src/cli/" + entrypoint, "--bundle",
                        "--platform=node", "--format=esm", "--outfile=" + str(stage / player)], cwd=client, check=True)
        record(player, dict(revision(client), project="txclient", node=output(["node", "--version"], client)))
        (stage / "manifest.json").write_text(json.dumps(dict(platform=target, artifacts=artifacts), indent=2) + "\n")
        stage.rename(dest)


def bundle_parser(description):
    parser = argparse.ArgumentParser(description=description)
    for name in ("txgame", "txclient", "bundle", "manifest", "output"):
        parser.add_argument("--" + name, type=lambda s: Path(s).resolve(), required=True)
    return parser

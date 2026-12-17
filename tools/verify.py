"""只使用清单和已交付文件，在临时目录核对普通服务包与玩家入口。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import tarfile
import tempfile


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verified_artifact(inputs, name):
    bundle, run = inputs
    path = bundle / name
    entry = json.loads((run / "manifest.json").read_text())["artifacts"][name]
    assert entry["path"] == name and sha(path) == entry["sha256"], name
    return path, entry["sha256"]


def check_program(archive, work):
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(work, filter="data")
    root = work / "program"
    meta = json.loads((root / "package.json").read_text())
    require(meta["environment"] == "test" and meta["diagnostics"] is False, "需要普通 test 包")
    require(sha(root / "server") == meta["binarySHA256"], "server 摘要不匹配")
    for name in ("start.sh", "server"):
        require(os.access(root / name, os.X_OK), f"{name} 缺少执行权限")
    assets = root / "assets/test"
    app = (assets / "app.yml").read_text()
    require("    kcp: null" in app and "directory: ../../config/current" in app, "普通配置不匹配")
    for path in assets.glob("*.yml"):
        for included in re.findall(r"#include\(([^)]+)\)", path.read_text()):
            require((path.parent / included).is_file(), f"缺少 {included}")
    current = root / "config/current"
    require(current.resolve(strict=True) == (root / "config/releases/initial").resolve(), "初始配置链接失配")
    edition = current / meta["edition"]
    config = json.loads((edition / "manifest.json").read_text())
    require(config["version"] == meta["dataVersion"] and "pvp_tbmap.json" in config["files"], "发布配置失配")
    for name, digest in config["files"].items():
        require(sha(edition / name) == digest, f"配置文件摘要不匹配 {name}")
    help_result = subprocess.run([root / "start.sh", "--help"], cwd=work, capture_output=True,
                                 text=True, timeout=15, check=True)
    require("-services" in help_result.stderr, "启动脚本未进入普通 server 参数入口")
    return meta["binarySHA256"]


def check_player(binary, work):
    config = work / "battle.yml"
    config.write_bytes((Path(__file__).parent / "fixtures/battle-public.yml").read_bytes())
    command = [binary, "--run-mode", "stdio"]
    def run(extra):
        return subprocess.run(command + extra, cwd=work, input='{"id":"e1","op":"exit"}\n',
                              capture_output=True, text=True, timeout=15)
    for extra in ([], ["--battle-config", config]):
        result = run(extra)
        result.check_returncode()
        reply = json.loads(result.stdout)
        require(reply.get("id") == "e1" and reply.get("type") == "result" and reply.get("ok") is True,
                "stdio 缺少匹配的成功终态")
    config.write_text("publicKey: invalid\n")
    rejected = run(["--battle-config", config])
    require(rejected.returncode != 0 and "publicKey" in rejected.stderr and not rejected.stdout,
            "错误公钥未在指令执行前被拒绝")


def verify(manifest, directory):
    selected = json.loads(manifest.read_text())
    machine = platform.machine()
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(machine, machine)
    require(selected["platform"] == f"{platform.system().lower()}/{arch}", "运行平台与清单不匹配")
    for name, project in (("program.tar.gz", "txgame"), ("txbot", "txbot")):
        entry = selected["artifacts"][name]
        require(entry["project"] == project and entry["path"] == name and
                re.fullmatch("[0-9a-f]{40}", entry["commit"]), f"{name} 制品身份有误")
        require(sha(directory / name) == entry["sha256"], f"{name} SHA-256 不匹配")
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary)
        server_sha = check_program(directory / "program.tar.gz", work)
        check_player(directory / "txbot", work)
    print(f"通过：普通 test 包与配置、stdio、有效和无效 KCP 公钥。server SHA-256 {server_sha}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    verify(args.manifest, args.directory.resolve())

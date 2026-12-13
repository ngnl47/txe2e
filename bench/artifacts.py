"""按本轮目标核验运行所需的制品，区分归档与进程的摘要。"""
import hashlib
import json
import platform
import sys
import tarfile

from tools.prepare import digest


def local_platform():
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(machine, machine)
    return f"{sys.platform}/{arch}"


def verify(bundle, target, expected_platform):
    manifest = json.loads((bundle / "manifest.json").read_bytes())
    if manifest["platform"] != expected_platform:
        raise ValueError("压测制品平台与执行平台不一致")
    artifacts = manifest["artifacts"]
    names = ["txbench"]
    if target == "managed":
        names += ["program-bench.tar.gz", "clusterctl"]
    for name in names:
        entry = artifacts.get(name, {})
        if entry.get("path") != name or digest(bundle / name) != entry["sha256"]:
            raise ValueError(f"制品缺失、路径或摘要不符 {name}")
    build = dict(ClientSHA256=artifacts["txbench"]["sha256"], ServerSHA256="")
    if target == "managed":
        with tarfile.open(bundle / "program-bench.tar.gz", "r:gz") as tar:
            meta = json.load(tar.extractfile("program/package.json"))
            if meta["environment"] != "test" or meta["diagnostics"] is not True:
                raise ValueError("需要独立的 test 诊断归档")
            with tar.extractfile("program/server") as server:
                # tar 的流不保证支持直接获取文件描述符。
                actual = hashlib.file_digest(server, "sha256").hexdigest()
            if meta["binarySHA256"] != actual:
                raise ValueError("诊断包内的服务程序摘要不符")
            build["ServerSHA256"] = actual
    return build

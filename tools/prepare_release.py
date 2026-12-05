"""用两份 txgen 导出配置为选定普通服务包制备发布、回滚验收制品。"""
import json
from pathlib import Path
import subprocess
import sys

from snapshot_bundle import bundle_parser, prepare_bundle, write_snapshot


def prepare_release(game, client, base, selected, dest, config_a, config_b):
    def build(work, stage, origin, game_meta, record):
        initial = work / "program/config/current/beijing"
        original = json.loads((initial / "manifest.json").read_bytes())
        items = json.loads((initial / "item_tbbase.json").read_bytes())
        for label, root, enabled in (("a", config_a, 1), ("b", config_b, 2)):
            snapshot = work / label
            subprocess.run([sys.executable, game / "cmd/package.py", "config", "--config-root", root,
                            "--output", snapshot], check=True)
            edition = snapshot / "beijing"
            config = json.loads((edition / "manifest.json").read_bytes())
            if any(config[key] != original[key] for key in ("schemaVersion", "edition", "timeZone")):
                raise ValueError(f"配置 {label} 与原程序包的结构、发行组或时区不符")
            other_files = dict(config["files"])
            other_files["item_tbbase.json"] = original["files"]["item_tbbase.json"]
            if other_files != original["files"]:
                raise ValueError(f"配置 {label} 还修改了道具表以外的文件")
            expected = [dict(row, enabled=row["id"] == enabled) for row in items]
            if not any(row["enabled"] for row in expected) or json.loads((edition / "item_tbbase.json").read_bytes()) != expected:
                raise ValueError(f"配置 {label} 应仅启用原道具 {enabled}")
            name = f"config-{label}.tar.gz"
            record(name, dict(game_meta, **write_snapshot(stage, name, snapshot, origin)))

    prepare_bundle(game, client, base, selected, dest, [], build, "bag-player.mjs", "bag-e2e.ts")


if __name__ == "__main__":
    parser = bundle_parser(__doc__)
    for flag in ("config-a", "config-b"):
        parser.add_argument("--" + flag, required=True, type=Path, help="txgen 已导出的服务端 json 根目录")
    args = parser.parse_args()
    prepare_release(args.txgame, args.txclient, args.bundle, args.manifest, args.output, args.config_a, args.config_b)

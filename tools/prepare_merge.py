"""为已选普通服务包准备同平台的合服工具与完整配置快照。"""
import subprocess

from snapshot_bundle import bundle_parser, prepare_bundle, write_snapshot


def prepare_merge(game, client, base, selected, dest):
    def build(work, stage, origin, game_meta, record):
        snapshot = work / "snapshot"
        subprocess.run([work / "txgame/merge-snapshot", "--source", work / "program/config/current",
                        "--output", snapshot], check=True)
        name = "merge-config.tar.gz"
        record(name, dict(game_meta, **write_snapshot(stage, name, snapshot, origin)))

    prepare_bundle(game, client, base, selected, dest, ["merge-snapshot", "server-merge", "merge-observe"],
                   build, "merge-player.mjs", "merge-player.ts")


if __name__ == "__main__":
    args = bundle_parser(__doc__).parse_args()
    prepare_merge(args.txgame, args.txclient, args.bundle, args.manifest, args.output)

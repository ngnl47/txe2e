"""构建机只接受与本轮请求、平台和实际文件相符的生产清单。"""
import hashlib
import json

import pytest
from tools.prepare import receive_game


@pytest.mark.parametrize("fault", ["", "platform", "missing", "extra", "unlisted", "path", "sha256"])
def test_receive_game(tmp_path, fault, monkeypatch):
    producer = tmp_path / "producer"
    names = ["clusterctl", "merge-snapshot"]

    def produce(cmd, check):
        assert cmd[cmd.index("--output") + 1] == producer
        assert [cmd[i + 1] for i, flag in enumerate(cmd) if flag == "--artifact"] == names
        producer.mkdir()
        artifacts = {}
        for name in names:
            (producer / name).write_bytes(name.encode())
            artifacts[name] = dict(path=name, sha256=hashlib.sha256(name.encode()).hexdigest(), project="txgame")
        manifest = dict(platform="test/platform", artifacts=artifacts)
        if fault == "platform":
            manifest["platform"] = "other/platform"
        elif fault == "missing":
            del artifacts["clusterctl"]
        elif fault == "extra":
            artifacts["unexpected"] = artifacts["clusterctl"]
        elif fault == "unlisted":
            (producer / "unexpected").touch()
        elif fault in ("sha256", "path"):
            artifacts["merge-snapshot"][fault] = "wrong"
        (producer / "manifest.json").write_text(json.dumps(manifest))

    monkeypatch.setattr("tools.prepare.subprocess.run", produce)
    if fault:
        with pytest.raises(ValueError):
            receive_game(tmp_path, producer, names, "test/platform")
    else:
        entries = receive_game(tmp_path, producer, names, "test/platform")
        assert entries["merge-snapshot"]["project"] == "txgame"

"""在分进程普通包中交叉核对大厅会话、房间自然终态与 Actor 回收。"""
import hashlib
import json
import os
import subprocess
import time

import pytest
from tools.ws_observer import observer_command


@pytest.mark.parametrize("cluster", [("room-lifecycle", "--actor-logs", "--control")], indirect=True)
def test_room_lifecycle(cluster, inputs):
    ctl, ready, observed, work = cluster
    env_dir = work / "environment"
    nodes = ready["nodes"]
    assert len({n["pid"] for n in nodes.values()}) == 4
    command, env = observer_command(inputs, ready, work, "room-lifecycle")
    with (work / "observer.log").open("w") as log:
        result = subprocess.run(command, env=env, cwd=work, stdout=subprocess.PIPE, stderr=log, timeout=120, check=True)
    player = observed["player"] = json.loads(result.stdout)
    initial, restored, fresh = (player[k] for k in ("initial", "restored", "fresh"))
    role, room = initial["roleID"], player["roomId"]
    assert role > 0 and room > 0
    assert all(s["roleID"] == role and s["gameOwner"] == nodes["game"]["instanceId"]
               for s in (initial, restored, fresh, player["afterEnd"]))
    assert restored["sessionID"] == initial["sessionID"] > 0
    assert fresh["sessionID"] > 0 and fresh["sessionID"] != initial["sessionID"]
    assert "requested room does not match bound actor" in player["rejected"]["message"]
    assert player["counts"] == [1, 2, 3, 4]
    start, final = player["started"], player["final"]
    program = env_dir / "program"
    edition = json.loads((program / "package.json").read_text())["edition"]
    maps = json.loads((program / "config/current" / edition / "pvp_tbmap.json").read_text())
    rules, = [m for m in maps if m["id"] == start["map"]["mapID"] == 1001]
    duration = rules["battleSeconds"] * 1000
    assert start["roomId"] == final["roomId"] == room and start["stage"] == "fighting"
    assert start["battleEndsAt"] - start["battleStartsAt"] == duration
    assert final["ended"] and final["actions"] == 4 and final["frame"] == duration // 50

    def transitions(node, kind, uid):
        log = (env_dir / nodes[node]["log"]).read_text()
        return [log.count(f"actor activation kind={kind} uid={uid} state={state}") for state in ("ready", "unloaded")]

    deadline = time.monotonic() + 10
    while transitions("pvp", "fightroom", room) == [1, 0] and time.monotonic() < deadline:
        time.sleep(.1)
    observed["roomAtEnd"] = transitions("pvp", "fightroom", room)
    observed["roleBeforeStop"] = transitions("game", "role", role)
    assert observed["roomAtEnd"] == [1, 1] and observed["roleBeforeStop"] == [1, 0]
    bundle, root = inputs
    txctl = bundle / "txctl"
    entry = json.loads((root / "manifest.json").read_bytes())["artifacts"]["txctl"]
    assert entry["path"] == "txctl" and hashlib.sha256(txctl.read_bytes()).hexdigest() == entry["sha256"]
    observed["lifecycle"] = {}
    for node in ("game", "pvp", "gate", "login"):
        states = observed["lifecycle"][node] = {}
        for op in ("drain", "wait-drained"):
            states[op] = subprocess.check_output([txctl, "--endpoint", nodes[node]["controlEndpoint"],
                                                  "--timeout", "30s", op], cwd=work, text=True, timeout=35).strip()
        assert states["drain"] in ("state=draining", "state=drained")
        assert states["wait-drained"] == "state=drained"
        assert ctl.request("stop", node=node)["old"]["exitCode"] == 0
        if node == "game":
            observed["roleAfterStop"] = transitions("game", "role", role)
            assert observed["roleAfterStop"] == [1, 1]
            os.kill(nodes["gate"]["pid"], 0)

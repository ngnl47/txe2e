"""运行公开的有限场景，记录本次制品实际执行的步骤。"""
import json
import subprocess

import pytest


@pytest.mark.parametrize("cluster,scenario,map_team", [
    ("lobby", "lobby", None), ("lobby", "replay", None), ("battle", "battle", None),
    ("battle", "battle-pair", (1001, 2)), ("battle", "battle-pair", (1002, 1)),
], indirect=["cluster"])
def test_player_scenario(cluster, inputs, scenario, map_team):
    _, ready, observed, work = cluster
    bundle, _ = inputs
    nodes = ready["nodes"]
    command = [bundle / "txbot", "--scenario", scenario, "--login", nodes["login"]["httpUrl"],
               "--credential", "debug:scenario-owner", "--peer-credential", "debug:scenario-peer"]
    observed["scenario"] = scenario
    if "arena" in nodes:
        command += ["--battle-config", nodes["arena"]["battleConfig"]]
    if map_team:
        map_id, team = map_team
        command += ["--battle-map", str(map_id), "--peer-team", str(team)]
        observed.update(mapID=map_id, peerTeam=team)
    for phase in (("new", "existing") if scenario == "lobby" else ("new",)):
        with (work / f"{phase}.stderr").open("w") as log:
            run = subprocess.run(command, cwd=work, stderr=log, stdout=subprocess.PIPE, timeout=100)
        assert run.returncode == 0, f"见 {log.name}"
        report = json.loads(run.stdout.splitlines()[-1])
        assert report["status"] == "passed"
        steps = observed[phase] = report["steps"]
        assert steps.count("CreateRole") == (1 if phase == "new" else 0)
        # 只检查能区分场景的关键步骤，具体协议和帧内容由普通 txbot 校验。
        if scenario == "lobby":
            assert "Notify→Pong" in steps and steps[-1] == "Ack sent"
        elif scenario == "replay":
            assert "same SID replay after last Ack" in steps and "replay Ack sent" in steps
        elif scenario == "battle":
            resume = steps.index("cached room credential + KCP Resume + recalibration")
            assert "input confirmed in PVP_Frames" in steps[:resume]
            assert "input confirmed in PVP_Frames" in steps[resume + 1:]
        else:
            assert "peer continues beyond 256 frames; owner resumes with original SID" in steps
            assert "new login queries current room; cold catchup from E=0 and recalibration" in steps

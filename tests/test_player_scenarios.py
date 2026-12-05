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
    if "arena" in nodes:
        command += ["--battle-config", nodes["arena"]["battleConfig"]]
    if map_team:
        map_id, team = map_team
        command += ["--battle-map", str(map_id), "--peer-team", str(team)]
    for phase in (("new", "existing") if scenario == "lobby" else ("new",)):
        with (work / f"{phase}.stderr").open("w") as log:
            run = subprocess.run(command, cwd=work, stderr=log, stdout=subprocess.PIPE, timeout=100)
        assert run.returncode == 0, f"见 {log.name}"
        report = json.loads(run.stdout.splitlines()[-1])
        assert report["status"] == "passed"
        observed[phase] = report["steps"]
        if scenario != "battle-pair":
            assert ("CreateRole" in report["steps"]) == (phase == "new")

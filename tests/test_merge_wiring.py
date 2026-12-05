"""验证合服制品在当前隔离环境的接线，后续四阶段使用同一组公开入口。"""
import json
import os
import subprocess
from urllib.parse import urlsplit

import pytest


@pytest.mark.parametrize("merge_environment", ["merge"], indirect=True)
def test_merge_wiring(merge_environment, inputs):
    ctl, ready, observed, work = merge_environment
    bundle, _ = inputs
    nodes = ready["nodes"]
    urls = [nodes[name]["httpUrl"] for name in ("login-a", "login-b")]
    config = work / "environment/program/assets/test/app.yml"
    def read_json(command, **kwargs):
        return json.loads(subprocess.check_output(command, cwd=work, timeout=45, **kwargs))

    players = read_json(["node", bundle / "merge-player.mjs", "servers"],
                        env=dict(os.environ, MERGE_LOGIN_URLS=",".join(urls)))
    assert players["loginChecks"] == [dict(url=url, serverIDs=[1, 2, 1001]) for url in urls]
    directory = read_json([bundle / "server-merge", "--config", config])
    assert directory["id"] == 1 and directory.get("revision", 0) == 0 and not directory.get("nodes")
    wiring = read_json([bundle / "merge-observe", "wiring", "--config", config])
    assert wiring["mongoDatabase"] == ready["mongoDatabase"]
    routes = ("user", "role", "main")
    assert wiring["mongoDatabases"] == dict.fromkeys(routes, ready["mongoDatabase"])
    assert wiring["mongoEndpoints"] == dict.fromkeys(routes, urlsplit(ready["mongoUrl"]).netloc)
    assert wiring["redisEndpoint"] == wiring["locatorEndpoint"] == urlsplit(ready["redisUrl"]).netloc
    assert wiring["redisDB"] == wiring["locatorDB"] == ready["redisDB"]
    assert wiring["locatorPrefix"] == ready["locatorPrefix"]
    observed.update(servers=players, directory=directory, wiring=wiring, exits={})
    for name in reversed(nodes):
        old = ctl.request("stop", node=name)["old"]
        assert old["instanceId"] == nodes[name]["instanceId"] and old["exitCode"] == 0
        observed["exits"][name] = old["exitCode"]

"""验证合服制品在当前隔离环境的接线，后续四阶段使用同一组公开入口。"""
import json
import subprocess
from urllib.parse import urlsplit

import pytest
from conftest import players


@pytest.mark.parametrize("merge_environment", ["merge"], indirect=True)
def test_merge_wiring(merge_environment, inputs):
    ctl, ready, observed, work = merge_environment
    bundle, _ = inputs
    nodes = ready["nodes"]
    urls = [nodes[name]["httpUrl"] for name in ("login-a", "login-b")]
    config = work / "environment/program/assets/test/app.yml"
    def read_json(command, **kwargs):
        return json.loads(subprocess.check_output(command, cwd=work, timeout=45, **kwargs))

    assert len(set(urls)) == 2
    with players(inputs, ready, work) as bot:
        checks = [dict(url=url, serverIDs=bot.request("player.servers", player="list", loginURL=url))
                  for url in urls]
    # Login 保留配置行序。逐端核对完整 ID，原始顺序留在观测记录中。
    observed["servers"] = dict(loginChecks=checks)
    for check in checks:
        assert sorted(check["serverIDs"]) == [1, 2, 1001]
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
    observed.update(directory=directory, wiring=wiring, exits={})
    for name in reversed(nodes):
        old = ctl.request("stop", node=name)["old"]
        assert old["instanceId"] == nodes[name]["instanceId"] and old["exitCode"] == 0
        observed["exits"][name] = old["exitCode"]

"""用已打包的 WS 观察器控制消费时点，在稳定阶段核对两端真实归属。"""
import hashlib
import json
import os
import subprocess
import time
from urllib.request import Request, urlopen
from tools.check_environment import command as send_command, process, read

import pytest
from tools.ws_observer import observer_command


def bindings(ready, side, player, attached):
    node = ready["nodes"]["gate-" + side]
    assert player["gate"] == node["instanceId"] and player["endpoint"] == node["wsUrl"]
    assert player["gameOwner"] == ready["nodes"]["game"]["instanceId"]
    return redis_binding(ready, side, player, attached)


def redis_binding(ready, side, player, attached):
    node = ready["nodes"]["gate-" + side]
    role, sid = player["roleID"], player["sessionID"]
    keys = [f"txgame:msgq:session:v2:{{{sid}}}", f"txgame:msgq:admission:v1:{{{role}}}"]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        rows = subprocess.check_output(["docker", "exec", ready["redisContainer"], "redis-cli",
                                        "-n", str(ready["redisDB"]), "--json", "MGET", *keys],
                                       text=True, timeout=5)
        session, admission = [json.loads(v) if v else {} for v in json.loads(rows)]
        if (session and admission and admission["SessionID"] == sid and admission["Attached"] == attached
                and admission["Header"]["ConnectionID"] == session["connectionId"]):
            assert session["sessionId"] == sid and session["roleId"] == role
            assert session["instanceId"] == node["instanceId"] and session["connectionId"] > 0
            return dict(role=role, sid=sid, cid=session["connectionId"], attached=attached)
        time.sleep(.05)
    pytest.fail(f"{side} 的 SID/CID 或接入状态未就绪")


def phase_data(work, prefix, child, timeout=30):
    path = work / (prefix + ".json")
    deadline = time.monotonic() + timeout
    while not path.exists():
        assert child.poll() is None and time.monotonic() < deadline, (prefix, work)
        time.sleep(.05)
    return json.loads(path.read_text())


def checked(work, prefix):
    marker = work / (prefix + ".checked.tmp")
    marker.write_text("{}")
    marker.replace(work / (prefix + ".checked.json"))


@pytest.mark.parametrize("cluster", ["dual-gate"], indirect=True)
def test_dual_gate(cluster, inputs):
    ctl, ready, observed, work = cluster
    command, env = observer_command(inputs, ready, work, "transports")
    nodes = ready["nodes"]
    assert set(nodes) == {"login", "game", "gate-a", "gate-b"}
    assert nodes["gate-a"]["instanceId"] != nodes["gate-b"]["instanceId"]
    assert nodes["game"]["nid"] and nodes["game"]["dueEndpoint"]
    assert nodes["gate-a"]["wsUrl"] != nodes["gate-b"]["wsUrl"]
    previous = {}
    with (work / "observer.log").open("w") as log:
        child = subprocess.Popen(command, cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            for phase in ("online", "a-offline", "a-restored", "b-offline", "b-restored"):
                prefix = "transports-" + phase
                players = phase_data(work, prefix, child)
                current = {}
                for side in ("a", "b"):
                    row = bindings(ready, side, players[side], phase != side + "-offline")
                    if previous:
                        old = previous[side]
                        assert (row["role"], row["sid"]) == (old["role"], old["sid"])
                        assert (row["cid"] != old["cid"]) == (phase == side + "-restored")
                    current[side] = row
                observed[phase] = previous = current
                checked(work, prefix)
            assert child.wait(timeout=30) == 0, log.name
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    result = json.loads((work / "transports-result.json").read_text())
    assert result["status"] == "passed" and [r["side"] for r in result["rounds"]] == ["a", "b"]
    switch = result["gateSwitch"]
    assert switch["old"]["gate"] == nodes["gate-a"]["instanceId"]
    assert switch["fresh"]["gate"] == nodes["gate-b"]["instanceId"]
    assert switch["fresh"]["roleID"] == switch["old"]["roleID"]
    assert switch["fresh"]["sessionID"] != switch["old"]["sessionID"]
    assert switch["rejected"] == "SessionEndedError"
    observed.update(rounds=result["rounds"], switch=switch, final=result["final"])

    old = ctl.request("stop", node="gate-a")["old"]
    assert old["exitCode"] == 0 and old["instanceId"] == nodes["gate-a"]["instanceId"]
    os.kill(nodes["gate-b"]["pid"], 0)
    bundle, _ = inputs
    with process([bundle / "txbot", "--run-mode", "stdio", "--login", nodes["login"]["httpUrl"]],
                 work, work / "survivor.log") as player:
        joined = send_command(player, "player.login", player="peer", credential="debug:survivor")["data"]
        new = ctl.request("start", node="gate-a")["new"]
        pong = send_command(player, "player.call", player="peer", command="System_Ping", args={"probeID": 17})
        assert pong["data"]["probeID"] == 17
        send_command(player, "exit")
    assert player.returncode == 0
    observed["survivor"] = joined["sessionId"]
    assert new["instanceId"] != old["instanceId"] and new["wsUrl"] == old["wsUrl"]
    observed["restartedGate"] = {"old": old["instanceId"], "new": new["instanceId"]}


@pytest.mark.parametrize("cluster", ["replacement"], indirect=True)
def test_login_replacement_and_gate_restart(cluster, inputs):
    ctl, ready, observed, work = cluster
    command, env = observer_command(inputs, ready, work, "replacement")
    nodes = ready["nodes"]
    assert set(nodes) == {"game", "pvp", "login-a", "login-b", "gate-a", "gate-b"}
    env["TXCLIENT_LOGIN_B_URL"] = nodes["login-b"]["httpUrl"]

    def stop(node):
        old = ctl.request("stop", node=node)["old"]
        assert old["instanceId"] == nodes[node]["instanceId"] and old["exitCode"] == 0
        with pytest.raises(ProcessLookupError):
            os.kill(old["pid"], 0)

    def start(node):
        new = ctl.request("start", node=node)["new"]
        old = nodes[node]
        assert new["instanceId"] != old["instanceId"] and new["pid"] != old["pid"]
        assert new["endpoint"] == old["endpoint"]
        observed[node] = dict(old=old, new=new)
        return new

    with process(command, work, work / "observer.log", env) as child:
        initial = {}
        for phase in ("online", "login-a-stopped", "login-b-stopped", "restart"):
            event = read(child, 60)
            assert event["phase"] == phase
            players = event["players"]
            reply = {"phase": phase}
            if phase != "restart":
                current = {s: bindings(ready, s, players[s], True) for s in ("a", "b")}
                if initial:
                    assert current == initial
                initial = current
                observed[phase] = current
            if phase == "online":
                stop("login-a")
            elif phase == "login-a-stopped":
                start("login-a")
                stop("login-b")
            elif phase == "login-b-stopped":
                login = start("login-b")
                request = Request(login["httpUrl"] + "/v1/sessions",
                                  json.dumps(dict(credential="debug:restored", serverID=1001)).encode(),
                                  headers={"Content-Type": "application/json"})
                with urlopen(request, timeout=5) as response:
                    ticket = json.load(response)
                target = ticket["gateTarget"]
                assert ticket["ticket"] and (target["instanceID"], "ws://" + target["endpoints"]["gate.websocket"]) in {
                    (nodes["gate-" + s]["instanceId"], nodes["gate-" + s]["wsUrl"]) for s in ("a", "b")}
            else:
                for side, key in (("a", "gate"), ("b", "websocketGate")):
                    node = "gate-" + side
                    stop(node)
                    reply[key] = start(node)["instanceId"]
            child.stdin.write((json.dumps(reply) + "\n").encode())
        result = read(child, 60)
        assert child.wait(timeout=15) == 0 and result["status"] == "passed"
    assert [r["phase"] for r in result["loginReplacements"]] == ["login-a-stopped", "login-b-stopped"]
    for side in ("a", "b"):
        outcome = result["restart"][side]
        assert outcome["rejection"] == "SessionEndedError" and outcome["fresh"]["gate"] == observed["gate-" + side]["new"]["instanceId"]
        assert outcome["fresh"]["roleID"] == initial[side]["role"]
        assert outcome["room"]["second"]["actions"] == 2
    observed.update(loginReplacements=result["loginReplacements"], restart=result["restart"], final=result["final"])


@pytest.mark.parametrize("cluster", ["dual-gate"], indirect=True)
def test_sid_capacity(cluster, inputs):
    _, ready, observed, work = cluster
    command, env = observer_command(inputs, ready, work, "capacity")
    bundle, root = inputs
    probe = bundle / "packet-config"
    entry = json.loads((root / "manifest.json").read_text())["artifacts"][probe.name]
    assert entry["path"] == probe.name and hashlib.sha256(probe.read_bytes()).hexdigest() == entry["sha256"]
    environment = work / "environment"
    paths = {node: str(environment / "program" / ("assets-" + node) / "test/app.yml")
             for node in ready["nodes"]}
    packet = json.loads(subprocess.check_output([probe], input=json.dumps(paths), text=True, timeout=10))
    assert packet.keys() == paths.keys() and all(value > 0 for value in packet.values())
    observed["packetConfig"] = dict(source="decoded-launch-config", processes=packet)

    with (work / "observer.log").open("w") as log:
        child = subprocess.Popen(command, cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            for side, limit, count, size in (("a", "messages", 1024, 512), ("b", "bytes", 64, 16384)):
                gate = ready["nodes"]["gate-" + side]
                logfile = environment / gate["log"]
                def events(message):
                    return [json.loads(line) for line in logfile.read_text().splitlines()
                            if f'"message":"{message}"' in line]
                limits, = events("msgq service initialized")
                assert (limits["maxBacklogMessages"], limits["maxBacklogBytes"]) == (1024, 1 << 20)
                stages = observed[limit] = {"limits": limits}
                for phase in ("online", "full", "recovered"):
                    prefix = f"capacity-{limit}-{phase}"
                    state = phase_data(work, prefix, child, 120)
                    target = "fresh" if phase == "recovered" else "victim"
                    victim = bindings(ready, side, state[target], True)
                    healthy = bindings(ready, side, state["healthy"], True)
                    assert healthy["role"] != victim["role"] and healthy["sid"] != victim["sid"]
                    stages[phase] = dict(victim=victim, healthy=healthy)
                    original = stages["online"]["victim"]
                    assert healthy == stages["online"]["healthy"]
                    if phase == "full":
                        assert victim == original
                        budget = state["budget"]
                        assert budget["messages"] == state["count"] == count
                        assert budget["bytes"] == state["retainedBytes"] == count * size
                        assert budget["charged"] < min(limits["maxTotalBacklogBytes"], limits["replayReclaimWatermark"])
                    if phase == "recovered":
                        assert victim["role"] == original["role"] and victim["sid"] != original["sid"]
                        assert state["rejection"] == "SessionEndedError"
                        key = "txgame:msgq:session:v2:{%s}" % original["sid"]
                        assert subprocess.check_output(["docker", "exec", ready["redisContainer"], "redis-cli",
                                                        "-n", str(ready["redisDB"]), "EXISTS", key], timeout=5).strip() == b"0"
                        eviction, = [e for e in events("msgq session evicted") if
                                     (e["instanceID"], e["roleID"], e["sessionID"], e["connectionID"]) ==
                                     (gate["instanceId"], original["role"], original["sid"], original["cid"])]
                        assert eviction["reason"] == "backlog_overflow"
                        stages["eviction"] = eviction
                    checked(work, prefix)
            assert child.wait(timeout=30) == 0, log.name
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    result = json.loads((work / "capacity-result.json").read_text())
    assert result["status"] == "passed" and [r["limit"] for r in result["rounds"]] == ["messages", "bytes"]
    observed.update(rounds=result["rounds"], final=result["final"])


@pytest.mark.parametrize("cluster", [("dual-gate", "--gate-budget", "8192", "4096")], ids=["dual-gate"], indirect=True)
def test_instance_budget(cluster, inputs):
    _, ready, observed, work = cluster
    command, env = observer_command(inputs, ready, work, "budget", "account-access.mjs")
    observed["limits"] = {}
    for name in ("gate-a", "gate-b"):
        log = work / "environment" / ready["nodes"][name]["log"]
        limits, = [json.loads(line) for line in log.read_text().splitlines()
                   if '"message":"msgq service initialized"' in line]
        assert (limits["maxTotalBacklogBytes"], limits["replayReclaimWatermark"]) == (8192, 4096)
        assert (limits["maxBacklogMessages"], limits["maxBacklogBytes"]) == (1024, 1 << 20)
        observed["limits"][name] = limits

    redis = ["docker", "exec", ready["redisContainer"], "redis-cli", "-n", str(ready["redisDB"])]
    with (work / "observer.log").open("w") as log:
        child = subprocess.Popen([*command, "due-dual"], cwd=work, env=env, stdout=subprocess.PIPE, stderr=log)
        try:
            for phase in ("budget-detached", "budget-recovered"):
                state = phase_data(work, phase, child)
                detached = phase == "budget-detached"
                rows = {}
                for label, side, attached in (("victim", "a" if detached else "b", not detached), ("healthy", "a", True)):
                    row = rows[label] = redis_binding(ready, side, state[label], attached)
                    key = "txgame:msgq:role:{%s}" % row["role"]
                    owner = json.loads(subprocess.check_output([*redis, "--raw", "GET", key], timeout=5))
                    assert owner["roleId"] == row["role"] and owner["instanceId"] == ready["nodes"]["gate-" + side]["instanceId"]
                assert rows["victim"]["role"] != rows["healthy"]["role"]
                if not detached:
                    old = observed["budget-detached"]["victim"]
                    assert state["oldSID"] == old["sid"] != rows["victim"]["sid"]
                    assert old["role"] == rows["victim"]["role"]
                    assert observed["budget-detached"]["healthy"] == rows["healthy"]
                    key = "txgame:msgq:session:v2:{%s}" % old["sid"]
                    assert subprocess.check_output([*redis, "EXISTS", key], timeout=5).strip() == b"0"
                observed[phase] = rows
                checked(work, phase)
            raw, _ = child.communicate(timeout=30)
            assert child.returncode == 0, log.name
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    result = json.loads(raw)
    assert result["rejection"] == "SessionEndedError"
    observed["client"] = result

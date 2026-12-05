"""通过真实选角、只读归属和按 NID 区分的业务日志验证宿主恢复。"""
import hashlib
import json
import socket
import subprocess
import time

import pytest
from tools.ws_observer import observer_command


def observe_competition(ready, role, race):
    """只读取本轮隔离 Redis 中由 Lua 实际执行的写入，按服务端顺序关联短暂的旧绑定。"""
    container = ready["redisContainer"]
    addr = subprocess.check_output(["docker", "port", container, "6379/tcp"], text=True, timeout=5)
    host, port = addr.strip().split(":")
    assert host == "127.0.0.1"
    with socket.create_connection((host, int(port)), timeout=5) as sock, sock.makefile("rb") as stream:
        sock.sendall(b"MONITOR\r\n")
        assert stream.readline() == b"+OK\r\n"
        outcomes = race()
        subprocess.run(["docker", "exec", container, "redis-cli", "ECHO", "ownership-race-complete"],
                       check=True, capture_output=True, timeout=5)
        records = []
        prefix = f'[{ready["redisDB"]} lua] '.encode()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            line = stream.readline()
            assert line, "Redis 观察提前结束"
            if line.rstrip().endswith(b'"ECHO" "ownership-race-complete"'):
                return outcomes, records
            _, sep, args = line.partition(prefix)
            if not sep or not args.startswith(b'"SET" "txgame:msgq:'):
                continue
            _, key, value = args.decode().split(" ", 2)
            key = json.loads(key)
            if key == f"txgame:msgq:admission:v1:{{{role}}}":
                row = json.loads(json.loads(value))
                header = row["Header"]
                records.append(dict(event="admission", sid=row["SessionID"], cid=header["ConnectionID"],
                                    headerSID=header["SessionID"], role=header["RoleID"], attached=row["Attached"],
                                    order=row["TicketOrder"]))
            elif key.startswith("txgame:msgq:session:v2:"):
                row = json.loads(json.JSONDecoder().raw_decode(value)[0])
                if row["roleId"] == role:
                    records.append(dict(event="binding", sid=row["sessionId"], cid=row["connectionId"],
                                        gate=row["instanceId"]))
        raise TimeoutError("未读到本轮竞争的结束标记")


def verify_takeover(rows, role, old_gate, new_gate, new_sid):
    def unique_binding(gate):
        matches = {(r["sid"], r["cid"]) for r in rows if r["event"] == "binding" and r["gate"] == gate}
        assert len(matches) == 1, (gate, matches)
        return matches.pop()

    old = unique_binding(old_gate)
    new = unique_binding(new_gate)
    assert old[0] > 0 and new_sid == new[0] and old[0] != new_sid and min(old[1], new[1]) > 0
    # 同一旧 Header 先在线、再确认解除；旧 SID 终止后才允许发布新接入。
    admission = iter(r for r in rows if r["event"] == "admission")
    for (sid, cid), attached in [(old, True), (old, False), ((0, 0), False), (new, True)]:
        row = next((r for r in admission if (r["sid"], r["headerSID"], r["cid"], r["role"], r["attached"])
                    == (sid, sid, cid, role if sid else 0, attached)), None)
        assert row is not None, (sid, cid, attached)
        if (sid, attached) == (old[0], True):
            old_order = row["order"]
        elif sid == new_sid:
            assert row["order"] > old_order


def check_owner(before, stopped, after, candidates):
    assert stopped == dict(before, exitConfirmed=True, games={})
    assert after["nid"] in candidates and after["nid"] != before["nid"]
    assert after == dict(stopped, nid=after["nid"], games=candidates)


def test_invalid_recovery_evidence():
    before = dict(nid="old", roleID=10, exitConfirmed=False, games={"old": "work"})
    stopped = dict(before, exitConfirmed=True, games={})
    candidates = {"new": "work"}
    after = dict(stopped, nid="new", games=candidates)
    for bad_stop, bad_after in [(dict(stopped, exitConfirmed=False), after), (dict(stopped, nid=""), after),
                                (stopped, dict(after, nid="old")), (stopped, dict(after, nid="unknown")),
                                (stopped, dict(after, roleID=11))]:
        with pytest.raises(AssertionError):
            check_owner(before, bad_stop, bad_after, candidates)


def test_takeover_requires_matching_disconnect_and_ready():
    def record(sid, cid, order, attached):
        return dict(event="admission", role=10 if sid else 0, sid=sid, headerSID=sid,
                    cid=cid, order=order, attached=attached)

    rows = [dict(event="binding", gate="a", sid=1, cid=7), record(1, 7, 1, True),
            record(1, 7, 1, False), record(0, 0, 1, False),
            dict(event="binding", gate="b", sid=2, cid=7), record(2, 7, 2, True)]
    verify_takeover(rows, 10, "a", "b", 2)
    for bad, ready_sid in [([], 2), (rows[:2] + rows[3:], 2), (rows[:2] + [dict(rows[2], cid=8)] + rows[3:], 2),
                           (rows[:-1], 2), (rows, 99)]:
        with pytest.raises(AssertionError):
            verify_takeover(bad, 10, "a", "b", ready_sid)


@pytest.mark.parametrize("cluster", [("ownership", "--actor-logs")], indirect=True)
def test_owner_recovery(cluster, inputs):
    ctl, ready, observed, work = cluster
    nodes = ready["nodes"]
    bundle, run = inputs
    command, env = observer_command(inputs, ready, work, "ownership", "account-access.mjs")
    probe = bundle / "account-observe"
    entry = json.loads((run / "manifest.json").read_text())["artifacts"][probe.name]
    assert entry["path"] == probe.name and entry["sha256"] == hashlib.sha256(probe.read_bytes()).hexdigest()

    def player(op, *args):
        return json.loads(subprocess.check_output([*command, op, *args], cwd=work, env=env, timeout=60))

    candidates = ("game-b", "game-c")
    for name in candidates:
        assert ctl.request("stop", node=name)["old"]["exitCode"] == 0
    seed = observed["seed"] = player("owner-seed")
    original = nodes["game-a"]
    role = seed["roleID"]
    assert role > 0 and seed["gameOwner"] == original["instanceId"]

    def snapshot():
        config = work / "environment/program/assets/test/app.yml"
        return json.loads(subprocess.check_output([probe, "ownership", "--config", config, "--role", str(role),
                                                  "--old-nid", original["nid"]], cwd=work, timeout=20))

    before = observed["before"] = snapshot()
    assert before == dict(roleID=role, nid=original["nid"], exitConfirmed=False, games={original["nid"]: "work"})
    assert ctl.request("stop", node="game-a")["old"]["exitCode"] == 0
    stopped = observed["stopped"] = snapshot()
    assert stopped == dict(before, exitConfirmed=True, games={})
    live = {name: ctl.request("start", node=name)["new"] for name in candidates}
    available = {node["nid"]: "work" for node in live.values()}
    assert len(available) == 2 and original["nid"] not in available
    assert snapshot() == dict(stopped, games=available)
    outcomes, rows = observe_competition(ready, role, lambda: player("owner-race", str(role)))
    observed.update(competition=outcomes, admissionWrites=rows)
    assert len(outcomes) == 2 and any(r["ready"] for r in outcomes)
    gates = [nodes["gate-a"]["instanceId"], nodes["gate-b"]["instanceId"]]
    for i, outcome in enumerate(outcomes):
        if outcome.get("closeCode") == 1006:
            winner = outcomes[1 - i]
            assert winner["ready"]
            verify_takeover(rows, role, gates[i], gates[1 - i], winner["sessionID"])
        elif not outcome["ready"]:
            assert outcome["rejection"] in ("HandshakeRejectedError", "SessionEndedError")
    after = observed["after"] = snapshot()
    check_owner(before, stopped, after, available)
    recovered = observed["recovery"] = player("owner-verify", str(role))
    assert recovered["roleID"] == role and snapshot() == after
    counts = {}
    for node in live.values():
        log = (work / "environment" / node["log"]).read_text()
        counts[node["nid"]] = log.count(f"actor activation kind=role uid={role} state=ready")
        if node["nid"] == after["nid"]:
            assert recovered["gameOwner"] == node["instanceId"]
    observed["activations"] = counts
    assert counts == {nid: int(nid == after["nid"]) for nid in available}

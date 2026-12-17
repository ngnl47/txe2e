"""用普通 txbot 控制消费时点，在稳定阶段核对两端真实归属。"""
import hashlib
import json
import os
import subprocess
import time
import pytest

from tools.check_environment import log_events
from tools.player import Player, until
from tools.lobby import confirmed, direct, fight, held_frames, mailbox, pair, replay_charge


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


def check_replay(original, replay, ack, o):
    assert original["sequence"] == ack + 1
    assert [r["sequence"] for r in replay] == [ack+1, ack+2, ack+3]
    assert replay[0] == original
    assert o["ack"] == o["restoreAck"] == ack and o["lastSentAck"] <= ack
    assert o["restoreAttempts"] == o["readyCount"] == 1 and o["upAttempts"] == 0


def notice(p, topic, text):
    start = p.obs()
    result = p.call("System_PublishNotify", content=text, **({"topic": topic} if topic else {"roleId": p.role}))
    event = p.take("GlobalNotify")
    assert event["data"]["content"] == text and result["delivered"] == 1
    assert event["sequence"] == start["ack"] + 1
    end = p.obs()
    assert end["ack"] == event["sequence"] + 1
    frames = p.frames(end, start["frameCount"])
    assert [f["sequence"] for f in frames] == [event["sequence"], end["ack"]]
    assert frames[-1]["requestSeq"] == end["lastRequestSeq"]
    assert p.op("ack")["sessionId"] == p.sid
    return event["data"]["content"]


@pytest.mark.parametrize("cluster", ["dual-gate"], indirect=True)
def test_dual_gate(cluster, bot):
    ctl, ready, observed, _ = cluster
    nodes = ready["nodes"]
    assert set(nodes) == {"login", "game", "gate-a", "gate-b"}
    assert nodes["gate-a"]["instanceId"] != nodes["gate-b"]["instanceId"]
    assert nodes["game"]["nid"] and nodes["game"]["dueEndpoint"]
    assert nodes["gate-a"]["wsUrl"] != nodes["gate-b"]["wsUrl"]
    clients, ids = pair(bot, nodes)
    previous = {}

    def phase(key):
        for side, p in clients.items():
            row = bindings(ready, side, ids[side], key != side + "-offline")
            if side in previous:
                old = previous[side]
                assert (row["role"], row["sid"]) == (old["role"], old["sid"])
                assert (row["cid"] != old["cid"]) == (key == side + "-restored")
            previous[side] = row
        observed[key] = previous.copy()

    phase("online")
    for side, other in (("a", "b"), ("b", "a")):
        p, peer = clients[side], clients[other]
        gate = nodes["gate-" + side]
        p.op("pause")
        before = p.obs()
        slow = ["slow-1", "slow-2"]
        for text in slow:
            assert direct(peer, p, text) == ids[other]["gameOwner"]
        peer.op("ack")
        paused = held_frames(p, before, 2)
        slow_gate = mailbox(gate, 1, charged=replay_charge(p.frames(paused, before["frameCount"])))
        p.op("resume", args=dict(generation=before["generation"]))
        assert [p.take("GlobalNotify")["data"]["content"] for _ in slow] == slow
        consumed = confirmed(p, paused)
        ack = consumed["ack"]
        slow_clear = mailbox(gate, 1)

        p.op("pause")
        texts = [side + t for t in ("未消费", "离线一", "离线二")]
        assert direct(peer, p, texts[0]) == ids[other]["gameOwner"]
        held = held_frames(p, consumed, 1)
        original, = p.frames(held, held["frameCount"] - 1, require_raw=True)
        p.op("disconnect")
        assert p.obs()["ack"] == ack
        phase(side + "-offline")
        for text in texts[1:]:
            assert direct(peer, p, text) == ids[other]["gameOwner"]
        peer_ack = peer.op("ack")["ack"]
        assert peer.obs()["lastSentAck"] == peer_ack >= ack + 3
        mailbox(nodes["gate-" + other], 1)
        pending = mailbox(gate, 1, charged=None)
        assert p.obs()["frameCount"] == held["frameCount"]
        assert p.op("restore")["sessionId"] == p.sid
        restored = until(p.obs, lambda o: o["held"] == 3)
        assert restored["generation"] != held["generation"] and restored["consumed"] == 0
        replay = p.frames(restored, require_raw=True)
        check_replay(dict(original, index=0), replay, ack, restored)
        assert mailbox(gate, 1, charged=replay_charge(replay)) == pending
        p.op("resume", args=dict(generation=restored["generation"]))
        assert [p.take("GlobalNotify")["data"]["content"] for _ in texts] == texts
        replay_done = confirmed(p, restored)
        assert replay_done["upAttempts"] == 0
        replay_clear = mailbox(gate, 1)
        p.call("Bag_Get")
        after = p.obs()
        assert after["upAttempts"] == 1 and after["lastRequestSeq"] == held["lastRequestSeq"] + 1
        p.op("ack")
        phase(side + "-restored")
        digests = [dict(sequence=f["sequence"], sha256=hashlib.sha256(f["raw"]).hexdigest()) for f in replay]
        observed[side] = dict(slow=dict(held=paused, gate=slow_gate, consumed=consumed, cleared=slow_clear),
                              peerAck=peer_ack, pending=pending, restored=restored,
                              replayDone=replay_done, replayCleared=replay_clear, nextRequestSeq=after["lastRequestSeq"],
                              replay=digests, cleared=mailbox(gate, 1))

    a, b = clients.values()
    a.op("disconnect")
    switched = Player(bot, "switched")
    switched.enter("debug:pair-a", nodes["gate-b"], a.role)
    assert switched.sid not in (a.sid, b.sid) and switched.access["accountId"] == a.access["accountId"]
    switched.call("Bag_Get")
    observed["switch"] = dict(old=ids["a"], fresh=switched.identity("switch"), rejection=a.ended())
    switched.op("logout")
    b.op("logout")
    observed["final"] = [mailbox(nodes["gate-" + s], 0) for s in clients]
    old = ctl.request("stop", node="gate-a")["old"]
    assert old["exitCode"] == 0 and old["instanceId"] == nodes["gate-a"]["instanceId"]
    os.kill(nodes["gate-b"]["pid"], 0)
    survivor = Player(bot, "survivor")
    survivor.enter("debug:survivor", nodes["gate-b"])
    new = ctl.request("start", node="gate-a")["new"]
    survivor.ping()
    observed["survivor"] = survivor.sid
    survivor.op("logout")
    assert new["instanceId"] != old["instanceId"] and new["wsUrl"] == old["wsUrl"]
    observed["restartedGate"] = {"old": old["instanceId"], "new": new["instanceId"]}


@pytest.mark.parametrize("cluster", ["replacement"], indirect=True)
def test_login_replacement_and_gate_restart(cluster, bot):
    ctl, ready, observed, _ = cluster
    nodes = ready["nodes"]
    assert set(nodes) == {"game", "pvp", "login-a", "login-b", "gate-a", "gate-b"}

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

    clients, ids = pair(bot, nodes)
    initial = observed["online"] = {s: bindings(ready, s, ids[s], True) for s in clients}
    surviving = observed["duringLoginStops"] = {}
    issued = {p.sid for p in clients.values()}
    previous = None
    for down, live in (("login-a", "login-b"), ("login-b", "login-a")):
        stop(down)
        probe = Player(bot, live)
        probe.enter("debug:replacement", nodes["gate-a"], previous.role if previous else None, nodes[live]["httpUrl"])
        probe.call("Bag_Get")
        if previous:
            assert previous.access["accountId"] == probe.access["accountId"]
        assert probe.sid not in issued
        issued.add(probe.sid)
        observed[down+"-stopped"] = probe.identity("login")
        probe.op("logout")
        previous = probe
        surviving[down] = {}
        for side, p in clients.items():
            p.call("Bag_Get")
            p.op("ack")
            mailbox(nodes["gate-" + side], 1)
            surviving[down][side] = bindings(ready, side, ids[side], True)
        assert surviving[down] == initial
        nodes[down] = start(down)
    ticket = Player(bot, "restored").ticket("debug:restored", url=nodes["login-b"]["httpUrl"])
    assert (ticket["gateId"], ticket["endpoint"]) in {(v["gate"], v["endpoint"]) for v in ids.values()}
    for side, p in clients.items():
        p.op("disconnect")
        node = "gate-" + side
        stop(node)
        nodes[node] = start(node)
    rooms = []
    for side, p in clients.items():
        rejection = p.ended()
        fresh = Player(bot, "new-" + side)
        fresh.enter("debug:pair-" + side, nodes["gate-" + side], p.role)
        identity = fresh.identity("new-" + side)
        assert all(identity[k] == ids[side][k] for k in ("endpoint", "accountID", "roleID", "gameOwner"))
        assert fresh.obs()["createAttempts"] == 0
        binding = bindings(ready, side, identity, True)
        assert fresh.sid not in issued
        issued.add(fresh.sid)
        room = fight(fresh)
        rooms.append(room["roomID"])
        observed[side] = dict(rejection=rejection, fresh=identity, binding=binding, room=room)
        fresh.op("logout")
        mailbox(nodes["gate-" + side], 0)
    assert len(set(rooms)) == 2


@pytest.mark.parametrize("cluster", ["dual-gate"], indirect=True)
def test_sid_capacity(cluster, inputs, bot):
    _, ready, observed, work = cluster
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

    for side, limit, count, size in (("a", "messages", 1024, 512), ("b", "bytes", 64, 16384)):
        gate = ready["nodes"]["gate-" + side]
        logfile = environment / gate["log"]

        initialized, = log_events(logfile.read_text(), "msgq service initialized")
        limits = initialized["attrs"]
        assert (limits["maxBacklogMessages"], limits["maxBacklogBytes"]) == (1024, 1 << 20)
        stages = observed[limit] = {"limits": initialized, "samples": []}
        victim, healthy = Player(bot, side), Player(bot, side + "-healthy")
        credential = "debug:capacity-" + side
        victim.enter(credential, gate)
        healthy.enter(credential + "-healthy", gate)
        topic = f"capacity.{healthy.role}"
        survivor = healthy.identity(topic)
        original = victim.identity("target")

        def checkpoint(phase, identity):
            rows = stages[phase] = dict(victim=bindings(ready, side, identity, True),
                                        healthy=bindings(ready, side, survivor, True))
            assert rows["healthy"] == stages["online"]["healthy"]
            assert rows["healthy"]["sid"] != rows["victim"]["sid"]
            assert rows["healthy"]["role"] != rows["victim"]["role"]
            return rows["victim"]

        def sample(label):
            notice(healthy, topic, label)
            stages["samples"].append(dict(stage=label, ack=healthy.obs()["ack"]))

        old = checkpoint("online", original)
        # 从真实通知校准，跨越 BON 长度前缀时再调一次。邮箱不收取外层 SID 序号。
        length = size
        for _ in range(3):
            content = "x" * length
            direct(healthy, victim, content)
            assert victim.take("GlobalNotify")["data"]["content"] == content
            o = victim.obs()
            frame, = victim.frames(o, o["frameCount"] - 1)
            actual = frame["rawBytes"] - 8
            assert actual == frame["payloadBytes"] + 13
            if actual == size:
                break
            length += size - actual
        assert actual == size
        ack = victim.op("ack")["ack"]
        sample("before")
        baseline = stages["baseline"] = mailbox(gate, 2)
        victim.op("pause")
        for i in range(count):
            assert direct(healthy, victim, str(i).ljust(length, "x")) == survivor["gameOwner"]
            if i + 1 == count // 2:
                sample("half")
        held = stages["held"] = held_frames(victim, o, count)
        sample("full")
        frames = victim.frames(held, o["frameCount"])
        assert len(frames) == count
        full = stages["budget"] = mailbox(gate, 2, charged=replay_charge(frames))
        assert full["charged"] < min(limits["maxTotalBacklogBytes"], limits["replayReclaimWatermark"])
        assert full["reclaimed"] == baseline["reclaimed"]
        for i, f in enumerate(frames, 1):
            assert f["sequence"] == ack + i and f["commandHash"] == frame["commandHash"]
            assert f["payloadBytes"] + 13 == f["rawBytes"] - 8 == size
        assert checkpoint("full", original) == old
        healthy.op("call", command="System_PublishNotify", args=dict(roleId=victim.role,
                   content="overflow".ljust(length, "x")), error="operation_failed")
        error = healthy.take("System_Error")
        assert error["data"]["code"] == 500 and error["requestSeq"] == healthy.obs()["lastRequestSeq"]
        until(victim.obs, lambda v: not v["connected"])
        stages["rejection"] = victim.ended()
        assert stages["rejection"]["restoreAck"] == ack
        healthy.op("ack")
        stages["afterEviction"] = mailbox(gate, 1)
        assert stages["afterEviction"]["reclaimed"] == baseline["reclaimed"]
        sample("after")
        fresh = Player(bot, side + "-fresh")
        fresh.enter(credential, gate, victim.role)
        assert fresh.sid != victim.sid and fresh.access["accountId"] == victim.access["accountId"]
        checkpoint("recovered", fresh.identity("new"))
        key = "txgame:msgq:session:v2:{%s}" % old["sid"]
        assert subprocess.check_output(["docker", "exec", ready["redisContainer"], "redis-cli",
                                        "-n", str(ready["redisDB"]), "EXISTS", key], timeout=5).strip() == b"0"
        evictions = log_events(logfile.read_text(), "msgq session evicted")
        identity = (gate["instanceId"], old["role"], old["sid"], old["cid"])
        eviction, = [e for e in evictions if tuple(e["attrs"][k] for k in
                     ("instanceID", "roleID", "sessionID", "connectionID")) == identity]
        assert eviction["attrs"]["reason"] == "backlog_overflow"
        stages["eviction"] = eviction
        fresh.op("logout")
        healthy.op("logout")
        stages["final"] = mailbox(gate, 0)


@pytest.mark.parametrize("cluster", [("dual-gate", "--gate-budget", "8192", "4096")], ids=["dual-gate"], indirect=True)
def test_instance_budget(cluster, bot):
    _, ready, observed, work = cluster
    observed["limits"] = {}
    for name in ("gate-a", "gate-b"):
        log = work / "environment" / ready["nodes"][name]["log"]
        initialized, = log_events(log.read_text(), "msgq service initialized")
        limits = initialized["attrs"]
        assert (limits["maxTotalBacklogBytes"], limits["replayReclaimWatermark"]) == (8192, 4096)
        assert (limits["maxBacklogMessages"], limits["maxBacklogBytes"]) == (1024, 1 << 20)
        observed["limits"][name] = initialized

    redis = ["docker", "exec", ready["redisContainer"], "redis-cli", "-n", str(ready["redisDB"])]
    gate_a, gate_b = (ready["nodes"]["gate-" + s] for s in ("a", "b"))
    victim, healthy, fresh = (Player(bot, name) for name in ("victim", "healthy", "fresh"))
    credential = "debug:budget"
    def budget_ready(p):
        notice(p, None, f"budget-ready-{p.role}")
        p.ping()
        assert p.op("ack")["ack"] == 3

    victim.enter(credential, gate_a)
    budget_ready(victim)
    healthy.enter("debug:healthy", gate_a)
    budget_ready(healthy)
    assert healthy.access["accountId"] != victim.access["accountId"]
    topic, other = f"bag.{victim.role}", f"budget.{healthy.role}"
    survivor = healthy.identity(other)

    def checkpoint(detached, identity):
        phase = "budget-detached" if detached else "budget-recovered"
        state = dict(victim=identity, healthy=survivor)
        rows = {}
        for label, side, attached in (("victim", "a" if detached else "b", not detached), ("healthy", "a", True)):
            row = rows[label] = redis_binding(ready, side, state[label], attached)
            key = "txgame:msgq:role:{%s}" % row["role"]
            owner = json.loads(subprocess.check_output([*redis, "--raw", "GET", key], timeout=5))
            assert owner["roleId"] == row["role"] and owner["instanceId"] == ready["nodes"]["gate-" + side]["instanceId"]
        assert rows["victim"]["role"] != rows["healthy"]["role"]
        if not detached:
            old = observed["budget-detached"]["victim"]
            assert victim.sid == old["sid"] != rows["victim"]["sid"]
            assert old["role"] == rows["victim"]["role"]
            assert observed["budget-detached"]["healthy"] == rows["healthy"]
            key = "txgame:msgq:session:v2:{%s}" % old["sid"]
            assert subprocess.check_output([*redis, "EXISTS", key], timeout=5).strip() == b"0"
        observed[phase] = rows

    def reward(p):
        item = p.call("Bag_Claim")["reward"]
        assert item["itemId"] > 0 and item["quantity"] == 1
        return item

    def add(view, item):
        key = str(item["itemId"])
        view[key] = dict(item, quantity=view.get(key, {}).get("quantity", 0) + item["quantity"])

    expected = victim.call("Bag_Get")["items"]
    original = victim.identity(topic)
    first = reward(victim)
    notice(victim, topic, json.dumps(first))
    empty = observed["empty"] = mailbox(gate_a, 2)
    victim.check_contiguous()
    victim.op("disconnect")
    checkpoint(True, original)
    for prefix in ("a", "b"):
        direct(healthy, victim, prefix * 1500)
    healthy.op("ack")
    pending = observed["pending"] = mailbox(gate_a, 2, charged=None)
    # 目标已离线，只有两次投递的内容长度能给出计费下界。
    assert pending["charged"] >= 2 * (1500 + 64)
    assert pending["reclaimed"] == empty["reclaimed"] and pending["charged"] < 4096 < pending["charged"] + 1500

    healthy.op("pause")
    before = healthy.obs()
    trigger = "h" * 1500
    ident = bot.send("player.submit", healthy.name, command="System_PublishNotify", args=dict(topic=other, content=trigger))
    try:
        held = observed["submitHeld"] = held_frames(healthy, before, 2)
        assert held["upAttempts"] == before["upAttempts"] + 1 and ident not in bot.results
        frames = healthy.frames(held, before["frameCount"])
        assert [f["sequence"] for f in frames] == [before["ack"] + 1, before["ack"] + 2]
        assert frames[-1]["requestSeq"] == held["lastRequestSeq"]
        reclaimed = observed["reclaimed"] = mailbox(gate_a, 1, charged=replay_charge(frames))
        assert reclaimed["reclaimed"] == empty["reclaimed"] + 1 and reclaimed["charged"] > 0
        observed["rejection"] = victim.ended()
        assert healthy.obs()["ack"] == held["lastSentAck"] == before["ack"]
    finally:
        healthy.op("resume", args=dict(generation=before["generation"]))
    event = healthy.take("GlobalNotify")
    assert event["sequence"] == before["ack"] + 1 and event["data"]["content"] == trigger
    assert bot.wait(ident)["delivered"] == 1
    done = observed["submitDone"] = confirmed(healthy, held)
    assert done["upAttempts"] == held["upAttempts"]
    observed["submitCleared"] = mailbox(gate_a, 1)

    fresh.enter(credential, gate_b, victim.role)
    budget_ready(fresh)
    assert fresh.access["accountId"] == victim.access["accountId"] and fresh.sid != victim.sid
    missed = reward(fresh)
    assert fresh.call("System_PublishNotify", topic=topic, content=json.dumps(missed))["delivered"] == 0
    identity = fresh.identity(topic)
    covered = reward(fresh)
    notice(fresh, topic, json.dumps(covered))
    snapshot = fresh.call("Bag_Get")["items"]
    for item in (first, missed, covered):
        add(expected, item)
    assert snapshot == expected
    observed["snapshot"] = snapshot
    view = snapshot.copy()
    delta = json.dumps(reward(fresh))
    add(view, json.loads(notice(fresh, topic, delta)))
    assert view == fresh.call("Bag_Get")["items"]
    observed["readback"] = view
    assert healthy.call("System_PublishNotify", topic=topic, content=delta)["delivered"] == 1
    assert fresh.take("GlobalNotify")["data"]["content"] == delta
    notice(healthy, other, "回收后继续投递")
    fresh.op("ack")
    final = observed["final"] = [mailbox(gate_a, 1), mailbox(gate_b, 1)]
    assert [m["reclaimed"] for m in final] == [empty["reclaimed"] + 1, 0]
    healthy.check_contiguous()
    fresh.check_contiguous()
    checkpoint(False, identity)


def test_gate_event_uses_top_level_message():
    text = ('{"message":"other","attrs":{"message":"msgq session evicted"}}\n'
            '{"message":"msgq session evicted","attrs":{"reason":"backlog_overflow"}}\n')
    eviction, = log_events(text, "msgq session evicted")
    assert eviction["attrs"]["reason"] == "backlog_overflow"


def test_replay_requires_original_bytes_and_no_early_ack_or_resend():
    original = dict(sequence=5, raw=b"abc", commandHash=12)
    replay = [dict(original, sequence=n) for n in (5, 6, 7)]
    facts = dict(ack=4, lastSentAck=4, restoreAck=4, restoreAttempts=1, upAttempts=0, readyCount=1)
    check_replay(original, replay, 4, facts)
    for invalid in ([original, *replay], replay[::-1], [dict(original, raw=b"def"), *replay[1:]],
                    [dict(original, commandHash=13), *replay[1:]]):
        with pytest.raises(AssertionError):
            check_replay(original, invalid, 4, facts)
    for key in facts:
        with pytest.raises(AssertionError):
            check_replay(original, replay, 4, dict(facts, **{key: facts[key] + 1}))

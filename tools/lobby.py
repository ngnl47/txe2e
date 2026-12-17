"""普通大厅场景共用的服务端指标与房间断言。"""
import time
from urllib.request import urlopen

from tools.player import Player, until


def metrics(text, *, publishing=False):
    fields = dict(sessions="sessions", charged="replay_budget_bytes", reclaimed="replay_reclaimed_sessions_total")
    if publishing:
        fields.update(published='downlink_published_total{kind="session"}',
                      errors='downlink_publish_errors_total{kind="session"}')
    sources = ("mailbox_source_available", "replay_budget_source_available")
    required = set(fields.values()).union(sources)
    samples = {}
    for line in text.splitlines():
        if not line.startswith("tx_msgq_"):
            continue
        parts = line.split()
        suffix = parts[0].removeprefix("tx_msgq_")
        if suffix not in required:
            continue
        if suffix in samples or len(parts) < 2:
            raise ValueError(f"邮箱指标重复或缺值 {suffix}")
        value = float(parts[1])
        if not value.is_integer() or value < 0:
            raise ValueError(f"邮箱指标数值无效 {suffix}")
        samples[suffix] = int(value)
    if missing := required - samples.keys():
        raise ValueError(f"邮箱指标缺失 {sorted(missing)}")
    for source in sources:
        if samples[source] != 1:
            raise ValueError(f"Gate 指标来源不可用 {source}")
    return {key: samples[suffix] for key, suffix in fields.items()}


def replay_charge(frames):
    """由客户端实收帧独立计算应计费用。去掉外层 SID 序号，每条编码载荷另计 64 字节。"""
    return sum(frame["rawBytes"] - 8 + 64 for frame in frames)


def mailbox(gate, sessions, *, charged=0):
    """核对稳定阶段的 SID 目录和计费。离线消息尚无实收帧时，传 None 只确认预算非空。"""
    def read(deadline):
        remaining = deadline - time.monotonic()
        assert remaining > 0, "读取 Gate 邮箱指标超出本轮期限"
        with urlopen(gate["metricsUrl"], timeout=min(2, remaining)) as response:
            return metrics(response.read().decode())

    def matches(m):
        if m["sessions"] != sessions:
            return False
        return m["charged"] > 0 if charged is None else m["charged"] == charged

    return until(read, matches)


def pair(bot, nodes):
    clients, ids = {}, {}
    for side in ("a", "b"):
        gate = nodes["gate-" + side]
        p = clients[side] = Player(bot, side)
        p.enter("debug:pair-" + side, gate)
        ids[side] = p.identity("topic-" + side)
        p.op("ack")
        mailbox(gate, 1)
    assert clients["a"].sid != clients["b"].sid
    return clients, ids


def direct(peer, target, content):
    response = peer.call("System_PublishNotify", roleId=target.role, content=content)
    assert response["delivered"] == 1
    return response["instanceId"]


def held_frames(p, before, count):
    """同代连接只收帧，消费进度与累计确认均应停在暂停点。"""
    held = until(p.obs, lambda o: o["held"] >= count)
    assert held["paused"] and held["connected"] and held["generation"] == before["generation"]
    assert held["held"] == count and held["frameCount"] == before["frameCount"] + count
    assert held["consumed"] == before["consumed"]
    assert held["ack"] == held["lastSentAck"] == before["ack"]
    return held


def confirmed(p, held):
    """客户端累计确认后还需单独采集 Gate 的裁剪结果。"""
    ack = p.op("ack")["ack"]
    done = p.obs()
    assert done["generation"] == held["generation"] and not done["paused"] and done["held"] == 0
    assert done["consumed"] == held["consumed"] + held["held"]
    assert done["ack"] == done["lastSentAck"] == ack == held["ack"] + held["held"]
    return done


def send_action(p, room, command):
    """只验证当前连接发起一次上行，执行结果另由房间查询或独立错误确认。"""
    before = p.obs()
    seq = p.op("send", command=command, args={"roomId": room})["requestSeq"]
    after = p.obs()
    assert after["generation"] == before["generation"]
    assert after["upAttempts"] == before["upAttempts"] + 1
    assert after["lastRequestSeq"] == seq > 0
    return seq


def current_state(p, room, deadline=None):
    current = p.op("call", command="FightRoom_Current", deadline=deadline)
    assert current["status"] == "fighting" and current["roomId"] == room
    state = current["state"]
    assert state["roomId"] == room and not state["ended"]
    return state


def action(p, room, count, command="PVP_Act", *, after_frame=-1):
    seq = send_action(p, room, command)
    # 跨节点的单向操作可能尚未执行。仅重复查询，不重发操作。
    def applied(state):
        assert state["actions"] in (count - 1, count)
        return state["actions"] == count and state["frame"] > after_frame

    return seq, until(lambda deadline: current_state(p, room, deadline), applied, interval=.05)


def fight(p):
    initial = p.call("FightRoom_Create", mapID=1001)["state"]
    room = initial["roomId"]
    assert room > 0 and initial["stage"] == "preparing"
    started = p.call("FightRoom_StartFight", roomId=room)["state"]
    assert started["roomId"] == room and started["battleEndsAt"] > time.time() * 1000
    entered = p.call("FightRoom_Enter", roomId=room)
    assert entered["roomId"] == room and entered["expiresAt"] == started["battleEndsAt"]
    assert entered["actions"] == 0 and entered["frame"] >= 0
    seq1, first = action(p, room, 1, after_frame=entered["frame"])
    seq2, second = action(p, room, 2, after_frame=first["frame"])
    assert seq2 > seq1
    assert entered["frame"] < first["frame"] < second["frame"]
    left = p.call("FightRoom_Leave", roomId=room)
    assert left["roomId"] == room
    assert not any(e["player"] == p.name for e in p.bot.events)
    return dict(roomID=room, entered=entered, requestSeqs=[seq1, seq2], first=first, second=second, left=left)

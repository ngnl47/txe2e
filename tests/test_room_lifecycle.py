"""分进程交叉核对大厅会话、独立 KCP 战斗、房间自然终局与 Actor 回收。"""
import hashlib
import json
import os
import subprocess
import time
from unittest.mock import Mock

import pytest
from tools.check_environment import actor_states
from tools.lobby import action, current_state, send_action
from tools.player import Player, claim, until
from tools.player_checks import catch_up_entry, wait_no_current


def battle_state(battle, room, deadline):
    update = battle.take("FightRoom_State", deadline)
    assert update["channel"] == "battle" and update["data"]["roomId"] == room
    return update["data"]


def observe_battle(battle, connected, step):
    """大厅操作已返回。以此后探测到的封帧号排除排队通知和在途旧帧。"""
    deadline = time.monotonic() + 10

    def progress(deadline):
        status = battle.bot.request("battle.status", player=battle.name, deadline=deadline)
        assert all(status[k] == connected[k] for k in ("roomId", "timelineId", "generation"))
        return status

    probe = battle.bot.request("battle.probe", player=battle.name, deadline=deadline)
    assert probe["timelineId"] == connected["timelineId"]
    baseline = progress(deadline)
    floor = max(step["frame"], baseline["sealedFrame"])
    while True:
        state = battle_state(battle, connected["roomId"], deadline)
        if state["frame"] > floor:
            break
    assert not state["ended"] and state["actions"] == step["actions"]
    # 状态通知本身也能推进 sealedFrame，必须等实际连续收帧追到这条通知。
    status = until(progress, lambda s: s["receivedFrame"] >= state["frame"], deadline=deadline)
    assert status["sealedFrame"] >= state["frame"]
    return dict(baseline=baseline, state=state, progress=status)


@pytest.mark.parametrize("case", ["queued", "watermark", "replaced", "live"])
def test_battle_requires_new_contiguous_frames_after_lobby_change(advance_time, case):
    connected = dict(roomId=7, generation=1, timelineId="original", sealedFrame=5, receivedFrame=5)
    # 断开时已封到 40，随后收到的 32～40 仍可能来自断开前。
    baseline = dict(connected, sealedFrame=40, receivedFrame=31)
    progress = dict(baseline, sealedFrame=60, receivedFrame=60, generation=2 if case == "replaced" else 1)
    replies = iter([dict(timelineId="original"), baseline, dict(progress, receivedFrame=40)])

    def request(op, *, player, deadline):
        assert deadline == 10
        if case == "watermark" and bot.request.call_count == 3:
            advance_time(9.99)
        return next(replies, progress)

    bot = Mock()
    bot.request.side_effect = request
    bot.events = [dict(player="p", channel="battle", name="FightRoom_State",
                       data=dict(roomId=7, frame=n, actions=3, ended=False))
                  for n in ([40] if case == "queued" else [40, 60])]
    bot.receive.side_effect = TimeoutError
    player = Player(bot, "p")
    step = dict(frame=23, actions=3)
    if case == "live":
        result = observe_battle(player, connected, step)
        assert result["baseline"] == baseline and result["state"]["frame"] == 60
        assert result["progress"] == progress
        assert [c.args[0] for c in bot.request.call_args_list] == ["battle.probe"] + ["battle.status"] * 3
    else:
        with pytest.raises(TimeoutError if case == "queued" else AssertionError):
            observe_battle(player, connected, step)


@pytest.mark.parametrize("cluster", [("battle", "--actor-logs", "--control")], indirect=True)
def test_room_lifecycle(cluster, inputs, bot):
    ctl, ready, observed, work = cluster
    env_dir = work / "environment"
    nodes = ready["nodes"]
    assert nodes["arena"]["service"] == "pvp"
    assert len({n["pid"] for n in nodes.values()}) == 4

    def login(name, role=None):
        p = Player(bot, name)
        p.enter("debug:lifecycle", nodes["gate"], role)
        return p, p.identity("lifecycle")

    p, initial = login("initial")
    before, reward = claim(p)
    assert not before and len(reward["items"]) == 1
    room = p.call("FightRoom_Create", mapID=1001)["state"]["roomId"]
    start = p.call("FightRoom_StartFight", roomId=room)["state"]
    steps = observed["actions"] = []

    def play(count, command="PVP_Act"):
        seq, state = action(p, room, count, command, after_frame=steps[-1]["frame"] if steps else 0)
        steps.append(dict(command=command, sessionID=p.sid, requestSeq=seq,
                          actions=state["actions"], frame=state["frame"]))

    play(1, "FightRoom_Act")
    assert p.call("FightRoom_Enter", roomId=room)["actions"] == 1
    seq = send_action(p, room + 1, "PVP_Act")
    deadline = time.monotonic() + 10
    event = p.take("System_Error", deadline)
    assert event["channel"] == "lobby" and event["requestSeq"] == seq
    assert event["data"]["code"] == 500
    state = current_state(p, room, deadline)
    next_seq = p.obs(deadline)["ack"]
    assert next_seq > event["sequence"] and state["actions"] == 1
    observed["wrongRoom"] = dict(requested=room + 1, requestSeq=seq, error=event,
                                 nextSequence=next_seq, frame=state["frame"], actions=state["actions"])
    play(2)
    assert p.call("FightRoom_Leave", roomId=room)["roomId"] == room
    assert p.call("FightRoom_Enter", roomId=room)["actions"] == 2
    # 保持初始玩家句柄的战斗连接。大厅换 SID 后同角色可通过新句柄查询原房间。
    battle = p
    bot.request("battle.enter", player=battle.name, args={"roomId": room})
    # 在同一期限内逐批确认入场历史。之后只靠实时广播推进连续收帧号。
    connected = catch_up_entry(bot, battle.name, room, battle.role, time.monotonic() + 15)
    observed["battle"] = dict(connected=connected)

    p.op("disconnect")
    observed["battle"]["disconnected"] = observe_battle(battle, connected, steps[-1])
    status = p.op("restore")
    assert (status["roleId"], status["sessionId"]) == (p.role, p.sid)
    restored = p.identity("restored")
    assert p.call("Bag_Get")["items"] == reward["items"]
    play(3)
    p.op("logout")
    observed["battle"]["loggedOut"] = observe_battle(battle, connected, steps[-1])
    p, fresh = login("fresh", p.role)
    current = current_state(p, room)
    assert current["actions"] == 3 and current["members"] == start["members"]
    observed["afterLogin"] = current
    entered = p.call("FightRoom_Enter", roomId=room)
    assert entered["roomId"] == room and entered["actions"] == 3
    play(4)
    deadline = time.monotonic() + start["map"]["battleSeconds"] + 10
    while True:
        final = battle_state(battle, room, deadline)
        if final["ended"]:
            break
    wait_no_current(lambda deadline: p.op("call", command="FightRoom_Current", deadline=deadline))
    assert not bot.events
    p.op("logout")
    p, after = login("after", p.role)
    assert p.call("Bag_Get")["items"] == reward["items"]
    p.op("release")
    player = observed["player"] = dict(initial=initial, restored=restored, fresh=fresh, afterEnd=after,
                                        roomId=room, started=start, final=final)
    initial, restored, fresh = (player[k] for k in ("initial", "restored", "fresh"))
    role, room = initial["roleID"], player["roomId"]
    assert role > 0 and room > 0
    assert all(s["roleID"] == role and s["gameOwner"] == nodes["game"]["instanceId"]
               for s in (initial, restored, fresh, player["afterEnd"]))
    assert restored["sessionID"] == initial["sessionID"] > 0
    assert fresh["sessionID"] > 0 and fresh["sessionID"] != initial["sessionID"]
    assert "requested room does not match bound actor" in event["data"]["message"]
    assert [step["actions"] for step in steps] == [1, 2, 3, 4]
    assert all(a["frame"] < b["frame"] for a, b in zip(steps, steps[1:]))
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
        states = actor_states(log, kind, uid)
        return [states.count("ready"), states.count("unloaded")]

    observed["roomAtEnd"] = until(lambda _: transitions("arena", "fightroom", room),
                                  lambda counts: counts != [1, 0], interval=.1)
    observed["roleBeforeStop"] = transitions("game", "role", role)
    assert observed["roomAtEnd"] == [1, 1] and observed["roleBeforeStop"] == [1, 0]
    bundle, root = inputs
    txctl = bundle / "txctl"
    entry = json.loads((root / "manifest.json").read_bytes())["artifacts"]["txctl"]
    assert entry["path"] == "txctl" and hashlib.sha256(txctl.read_bytes()).hexdigest() == entry["sha256"]
    observed["lifecycle"] = {}
    for node in ("game", "arena", "gate", "login"):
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

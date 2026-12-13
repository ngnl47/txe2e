"""只操作普通 txbot 的公开指令。一个句柄对应一个玩家，票据明文不进入证据。"""
import base64
import time


def until(read, predicate, *, deadline=None, interval=.025):
    """每次读取共用同一个单调时钟截止点，过期后即使条件满足也失败。"""
    if deadline is None:
        deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        value = read(deadline)
        matched = predicate(value)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if matched:
            return value
        time.sleep(min(interval, remaining))
    raise AssertionError("等待结果超出本轮期限")


class Player:
    def __init__(self, bot, name):
        self.bot = bot
        self.name = name

    def op(self, op, **fields):
        return self.bot.request("player." + op, player=self.name, **fields)

    def call(self, command, **args):
        return self.op("call", command=command, args=args)

    def ticket(self, credential, gate=None, url="", server=1001):
        def issue(deadline):
            t = self.op("ticket", credential=credential, serverId=server, loginURL=url, deadline=deadline)
            assert t["serverId"] == server and t["accountId"] > 0 and t["ticketId"]
            return t

        ticket = until(issue, lambda t: gate is None or t["gateId"] == gate["instanceId"], interval=.05)
        if gate:
            assert ticket["endpoint"] == gate["wsUrl"]
        self.access = ticket
        return ticket

    def connect(self, **ticket):
        state = self.op("connect", observe=True, args=ticket or {"ticketId": self.access["ticketId"]})
        assert state["sessionId"] == 0 and state["roleId"] == 0

    def enter(self, credential, gate=None, role=None, url="", server=1001):
        t = self.ticket(credential, gate, url, server)
        self.connect()
        if role is None:
            assert t["roles"] == []
            role = self.op("createRole", args={"name": self.name})["roleId"]
            account = self.obs()
            assert account["connected"] and not account["readyCount"]
            assert self.op("status")["sessionId"] == 0
        else:
            assert any(r["roleID"] == role and r["serverID"] == server for r in t["roles"])
        status = self.op("selectRole", roleId=role)
        assert status["roleId"] == role > 0 and status["sessionId"] > 0
        self.role, self.sid = role, status["sessionId"]
        return status

    def identity(self, topic):
        sub = self.call("System_SubscribeNotify", topic=topic)
        assert sub["topic"] == topic and sub["instanceId"]
        return dict(roleID=self.role, sessionID=self.sid, accountID=self.access["accountId"],
                    gate=self.access["gateId"], endpoint=self.access["endpoint"], gameOwner=sub["instanceId"])

    def obs(self, deadline=None):
        o = self.op("observation", deadline=deadline)
        assert not o["overflow"]
        return o

    def frames(self, snapshot, start=0, *, require_raw=False):
        cursor = dict(generation=snapshot["generation"], index=start)
        result = []
        data = bytearray()
        while len(result) + start < snapshot["frameCount"]:
            page = self.op("frames", args=cursor)
            assert page["frames"]
            for f in page["frames"]:
                assert f["index"] == start + len(result) and f["offset"] == len(data)
                if f.get("redacted"):
                    # 凭据响应只保留元数据，仍占一个完整序号。
                    assert not require_raw, "回放比对需要原始帧"
                    assert not data and "raw" not in f
                    result.append(f)
                else:
                    data.extend(base64.b64decode(f["raw"], validate=True))
                    assert len(data) <= f["rawBytes"]
                    if len(data) < f["rawBytes"]:
                        continue
                    assert int.from_bytes(data[:8], "big") == f["sequence"]
                    result.append(dict(f, raw=bytes(data)))
                    data.clear()
                if len(result) + start == snapshot["frameCount"]:
                    return result
            cursor = page["next"]
        return result

    def check_contiguous(self):
        # 用于从首次 Ready 连续消费至检查点、未换代的连接。
        o = self.obs()
        assert o["frameCount"] == o["consumed"] == o["ack"]
        assert [f["sequence"] for f in self.frames(o)] == list(range(1, o["ack"] + 1))

    def take(self, name, deadline=None):
        if deadline is None:
            deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            for i, event in enumerate(self.bot.events):
                if event["player"] == self.name:
                    assert event["name"] in ((name,) if isinstance(name, str) else name), event["name"]
                    return self.bot.events.pop(i)
            self.bot.receive(deadline)
        raise AssertionError(f"等待 {name} 超出本轮期限")

    def ping(self):
        assert self.call("System_Ping", probeID=17)["probeID"] == 17

    def ended(self):
        self.op("restore", error="session_ended")
        o = self.obs()
        assert o["endedCount"] == o["restoreAttempts"] == 1 and not o["readyCount"]
        return o


def claim(p):
    before = p.call("Bag_Get")["items"]
    reply = p.call("Bag_Claim")
    reward = reply["reward"]
    key = str(reward["itemId"])
    assert reward["quantity"] == 1
    expected = dict(before)
    expected[key] = dict(itemId=reward["itemId"], quantity=before.get(key, {}).get("quantity", 0) + 1)
    assert reply["items"] == expected == p.call("Bag_Get")["items"]
    return before, reply

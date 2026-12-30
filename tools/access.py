"""本轮独占环境中的 UID 接入记录及 Gate 换实例后的首次完整登录。"""
import json
import subprocess
import time

from tools.player import Player, until


def access_key(ready, role):
    return f'{ready["locatorPrefix"]}:locate:user:{role}:gate'


def decode_access(role, value):
    record = json.loads(value)
    gate, sid, cid, seq = (record[k] for k in ("GateInstanceID", "SID", "CID", "LastAcceptedTicketSeq"))
    assert role > 0 and seq > 0
    assert (gate and sid > 0 and cid > 0) or (gate, sid, cid) == ("", 0, 0)
    return dict(role=role, gate=gate, sid=sid, cid=cid, ticketSeq=seq)


def read_access(ready, role):
    raw = subprocess.check_output(["docker", "exec", ready["redisContainer"], "redis-cli",
                                   "-n", str(ready["redisDB"]), "--raw", "GET", access_key(ready, role)], timeout=5)
    return decode_access(role, raw)


def wait_retired(ready, old):
    expected = dict(old, gate="", sid=0, cid=0)
    return until(lambda _: read_access(ready, old["role"]), lambda current: current == expected, interval=.1)


def reject_first_login(bot, ready, gate, credential, old):
    """新 Gate 首次发现原实例登记缺失，暂拒期间不可改写遗留归属。"""
    assert gate["instanceId"] != old["gate"] and read_access(ready, old["role"]) == old
    p = Player(bot, "guard-" + str(old["role"]))
    p.ticket(credential, gate)
    p.connect()
    p.op("selectRole", roleId=old["role"], error="rejected")
    facts = p.obs()
    assert facts["selectAttempts"] == facts["rejections"] == 1 and not facts["readyCount"]
    assert not facts["connected"] and not facts["endedCount"]
    status = p.op("status")
    assert status["sessionId"] == status["roleId"] == 0
    p.op("release")
    assert read_access(ready, old["role"]) == old
    return facts


def wait_for_guard():
    # Discovery 自接替者首次核验登记缺失起保护 10 秒。重新签票前等满该窗口。
    time.sleep(10)

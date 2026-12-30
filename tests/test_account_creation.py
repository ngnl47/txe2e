"""验证选角前后的线上帧、Mongo 确认投影及同轮两个 Game 的实际归属。"""
import hashlib
import json
import subprocess
from urllib.request import Request, urlopen

import pytest
from tools.player import Player, until


def login(login_url, account):
    request = Request(login_url + "/v1/sessions", json.dumps(dict(credential=account, serverID=1001)).encode(),
              headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=5) as response:
        return json.load(response)


@pytest.mark.parametrize("cluster", ["lobby"], indirect=True)
def test_new_account_allocations(cluster, bot):
    _, ready, observed, _ = cluster
    accounts = []
    tickets = set()
    for credential in ("debug:allocation-a", "debug:allocation-b"):
        session = Player(bot, credential.split(":")[1]).ticket(credential)
        assert session["roles"] == []
        ticket = session["ticketId"]
        if not isinstance(ticket, str) or not ticket or ticket in tickets:
            pytest.fail("Login 返回空票据或重复票据")
        tickets.add(ticket)
        accounts.append(session["accountId"])
    assert accounts[0] != accounts[1]
    observed.update(accountIDs=accounts, distinctTickets=len(tickets), serverID=1001, initialRoleCounts=[0, 0])


@pytest.mark.parametrize("cluster", ["account"], indirect=True)
def test_cross_game_creation_and_gate_takeover(cluster, inputs, bot):
    _, ready, observed, work = cluster
    bundle, root = inputs
    manifest = json.loads((root / "manifest.json").read_text())["artifacts"]
    entry = manifest["account-observe"]
    with (bundle / "account-observe").open("rb") as artifact:
        assert entry["path"] == "account-observe" and hashlib.file_digest(artifact, "sha256").hexdigest() == entry["sha256"]
    nodes = ready["nodes"]
    games = {n["instanceId"] for n in nodes.values() if n["service"] == "game"}
    assert len(games) == 2
    observed.update(gameInstanceIDs=sorted(games), attempts=[])
    for attempt in range(1, 17):
        credential = f"debug:creation-{attempt}"
        p = Player(bot, f"create-{attempt}")
        p.enter(credential)
        p.ping()
        facts = p.obs()
        assert facts["readyCount"] == facts["createAttempts"] == facts["selectAttempts"] == 1
        created = dict(accountID=p.access["accountId"], roleID=p.role, sessionID=p.sid,
                       createRequests=facts["createAttempts"], roleLoginRequests=facts["selectAttempts"])
        listed = p.ticket(credential)
        assert listed["accountId"] == created["accountID"]
        assert [(r["roleID"], r["serverID"]) for r in listed["roles"]] == [(p.role, 1001)]
        p.op("logout")
        p.op("release")
        raw = json.dumps(created).encode()
        snapshot = json.loads(subprocess.check_output([
            bundle / "account-observe", "--redis", ready["redisUrl"], "--locator-prefix", ready["locatorPrefix"],
            "--mongo", ready["mongoUrl"], "--database", ready["mongoDatabase"],
        ], input=raw, cwd=work, timeout=20))
        observed["attempts"].append(dict(creation=created, readyCount=facts["readyCount"], snapshot=snapshot))
        assert snapshot["accountID"] == created["accountID"] and snapshot["roleID"] == created["roleID"]
        assert snapshot["originServerID"] == 1001 and snapshot["pendingCount"] == 0
        owners = {snapshot["accountInstanceID"], snapshot["roleInstanceID"]}
        assert owners <= games
        if owners == games:
            break
    else:
        pytest.fail("16 个独立账号均未取得跨 Game 的实际绑定")

    login_url = nodes["login"]["httpUrl"]

    player = Player(bot, "owner")
    owner = player.ticket(credential)
    assert owner["accountId"] == created["accountID"]
    for _ in range(4):
        gm = login(login_url, "debug:borrower")
        if gm["gateTarget"]["instanceID"] != owner["gateId"]:
            break
    else:
        pytest.fail("借号方未取得另一台存活 Gate 的票据")
    assert gm["accountID"] != owner["accountId"]
    ticket_input = dict(ticket=gm["ticket"], gate=gm["gateTarget"]["instanceID"],
                        accountID=owner["accountId"], roleID=created["roleID"])
    tickets = json.loads(subprocess.check_output([bundle / "account-observe", "borrow-tickets"],
                         input=json.dumps(ticket_input).encode(), cwd=work, timeout=10))
    role = created["roleID"]
    player.connect()
    original = player.op("selectRole", roleId=role)
    assert original["roleId"] == role and original["sessionId"] > 0
    endpoint = "ws://" + gm["gateTarget"]["endpoints"]["gate.websocket"]
    refused = Player(bot, "refused")
    refused.connect(endpoint=endpoint, ticket=tickets["nonForce"])
    refused.op("selectRole", roleId=role, error="rejected")
    refusal = refused.obs()
    assert refusal["rejections"] == refusal["selectAttempts"] == 1 and refusal["readyCount"] == 0
    player.ping()
    assert player.op("status")["sessionId"] == original["sessionId"]

    borrower = Player(bot, "borrower")
    borrower.connect(endpoint=endpoint, ticket=tickets["force"])
    taken = borrower.op("selectRole", roleId=role)
    assert taken["roleId"] == role and taken["sessionId"] > 0
    generation = borrower.obs()["generation"]
    until(player.obs, lambda o: not o["connected"])
    old_recovery = player.ended()
    stale = Player(bot, "stale")
    stale.connect(ticketId=owner["ticketId"])
    stale.op("selectRole", roleId=role, error="session_ended")
    old_ticket = stale.obs()
    assert old_ticket["endedCount"] == old_ticket["selectAttempts"] == 1 and old_ticket["readyCount"] == 0
    borrower.op("disconnect")
    restored = borrower.op("restore")
    assert restored["sessionId"] == taken["sessionId"] and restored["roleId"] == role
    recovery = borrower.obs()
    assert recovery["generation"] != generation and recovery["restoreAttempts"] == recovery["readyCount"] == 1
    borrower.ping()

    fresh = Player(bot, "returned")
    fresh.enter(credential, role=role)
    assert fresh.access["accountId"] == owner["accountId"] and fresh.obs()["createAttempts"] == 0
    displaced = until(borrower.obs, lambda o: not o["connected"])
    fresh.ping()
    fresh.op("logout")
    logged_out = fresh.ended()
    sessions = [original["sessionId"], taken["sessionId"], fresh.sid]
    gates = [owner["gateId"], gm["gateTarget"]["instanceID"]]
    assert set(gates) == {n["instanceId"] for n in nodes.values() if n["service"] == "gate"}
    assert len(set(sessions)) == 3
    observed["borrow"] = dict(gateInstanceIDs=gates, sessionIDs=sessions, roleID=role, refused=refusal,
                              oldTicket=old_ticket, oldRecovery=old_recovery, borrowerGeneration=generation,
                              restored=restored, recovery=recovery, displaced=displaced, loggedOut=logged_out)

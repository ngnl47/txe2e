"""验证选角前后的线上帧、Mongo 确认投影及同轮两个 Game 的实际归属。"""
import hashlib
import json
import subprocess
from urllib.request import Request, urlopen

import pytest


def login(login_url, account):
    request = Request(login_url + "/v1/sessions", json.dumps(dict(credential=account, serverID=1001)).encode(),
              headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=5) as response:
        return json.load(response)


@pytest.mark.parametrize("cluster", ["lobby"], indirect=True)
def test_new_account_allocations(cluster):
    _, ready, observed, _ = cluster
    url = ready["nodes"]["login"]["httpUrl"]
    accounts = []
    tickets = set()
    for credential in ("debug:allocation-a", "debug:allocation-b"):
        session = login(url, credential)
        assert type(session["accountID"]) is int and session["accountID"] > 0
        assert session["serverID"] == 1001 and session["roles"] == []
        ticket = session["ticket"]
        if not isinstance(ticket, str) or not ticket or ticket in tickets:
            pytest.fail("Login 返回空票据或重复票据")
        tickets.add(ticket)
        accounts.append(session["accountID"])
    assert accounts[0] != accounts[1]
    observed.update(accountIDs=accounts, distinctTickets=len(tickets), serverID=1001, initialRoleCounts=[0, 0])


@pytest.mark.parametrize("cluster", ["account"], indirect=True)
def test_cross_game_creation_and_gate_takeover(cluster, inputs):
    _, ready, observed, work = cluster
    bundle, root = inputs
    manifest = json.loads((root / "manifest.json").read_text())["artifacts"]
    for name in ("account-access.mjs", "account-observe"):
        with (bundle / name).open("rb") as artifact:
            assert manifest[name]["path"] == name and hashlib.file_digest(artifact, "sha256").hexdigest() == manifest[name]["sha256"]
    nodes = ready["nodes"]
    games = {n["nid"] for n in nodes.values() if n["service"] == "game"}
    assert len(games) == 2
    observed.update(gameNIDs=sorted(games), attempts=[])
    for attempt in range(1, 17):
        credential = f"debug:creation-{attempt}"
        raw = subprocess.check_output(["node", bundle / "account-access.mjs", "create",
                                       nodes["login"]["httpUrl"], credential], cwd=work, timeout=30)
        created = json.loads(raw)
        assert created["createRequests"] == created["roleLoginRequests"] == 1
        snapshot = json.loads(subprocess.check_output([
            bundle / "account-observe", "--redis", ready["redisUrl"], "--locator-prefix", ready["locatorPrefix"],
            "--mongo", ready["mongoUrl"], "--database", ready["mongoDatabase"],
        ], input=raw, cwd=work, timeout=20))
        observed["attempts"].append(dict(creation=created, snapshot=snapshot))
        assert snapshot["accountID"] == created["accountID"] and snapshot["roleID"] == created["roleID"]
        assert snapshot["originServerID"] == 1001 and snapshot["pendingCount"] == 0
        owners = {snapshot["accountNode"], snapshot["roleNode"]}
        assert owners <= games
        if owners == games:
            break
    else:
        pytest.fail("16 个独立账号均未取得跨 Game 的实际绑定")

    login_url = nodes["login"]["httpUrl"]

    owner = login(login_url, credential)
    assert owner["accountID"] == created["accountID"]
    for _ in range(4):
        gm = login(login_url, "debug:borrower")
        if gm["gateTarget"]["instanceID"] != owner["gateTarget"]["instanceID"]:
            break
    else:
        pytest.fail("借号方未取得另一台存活 Gate 的票据")
    assert gm["accountID"] != owner["accountID"]
    ticket_input = dict(ticket=gm["ticket"], gate=gm["gateTarget"]["instanceID"],
                        accountID=owner["accountID"], roleID=created["roleID"])
    tickets = json.loads(subprocess.check_output([bundle / "account-observe", "borrow-tickets"],
                         input=json.dumps(ticket_input).encode(), cwd=work, timeout=10))
    payload = dict(owner=owner, nonForce=dict(gm, ticket=tickets["nonForce"]), force=dict(gm, ticket=tickets["force"]),
                   credential=credential, loginURL=login_url, roleID=created["roleID"])
    result = json.loads(subprocess.check_output(["node", bundle / "account-access.mjs", "borrow"],
                        input=json.dumps(payload).encode(), cwd=work, timeout=60))
    assert set(result["gateInstanceIDs"]) == {n["instanceId"] for n in nodes.values() if n["service"] == "gate"}
    assert len(set(result["sessionIDs"])) == 3
    assert all(result[key] is True for key in ("nonForceRejected", "forcedTakeover", "oldRecoveryRejected",
                                              "oldAccountRejected", "gmRestored", "playerReturned", "logoutRejected"))
    observed["borrow"] = result

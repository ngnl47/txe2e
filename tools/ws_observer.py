"""校验 WS 观察器制品并使用本轮已就绪的接入端点。"""
import hashlib
import json
import os


def observer_command(inputs, ready, work, case, artifact="dual-gate.mjs"):
    bundle, root = inputs
    observer = bundle / artifact
    entry = json.loads((root / "manifest.json").read_text())["artifacts"][observer.name]
    assert entry["path"] == observer.name and hashlib.sha256(observer.read_bytes()).hexdigest() == entry["sha256"]
    env = dict(os.environ, TXCLIENT_LOGIN_URL=ready["nodes"]["login-a" if case == "replacement" else "login"]["httpUrl"], TXCLIENT_CREDENTIAL="debug:" + case,
               TXCLIENT_PHASE_DIR=str(work), TXCLIENT_DUE_CASE=case, TXCLIENT_VERIFY_MANAGED_DATA="0")
    if case == "room-lifecycle":
        env["TXCLIENT_GATE_A"] = ready["nodes"]["gate"]["instanceId"]
        return ["node", observer], env
    for side in ("a", "b"):
        gate = ready["nodes"]["gate-" + side]
        env["TXCLIENT_GATE_" + side.upper()] = gate["instanceId"]
        env["TXCLIENT_GATE_" + side.upper() + "_METRICS_URL"] = gate["metricsUrl"]
    return ["node", observer], env

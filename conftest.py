"""制品身份、单用例环境及玩家公开控制；日志与退出结果按运行目录保存。"""
from contextlib import contextmanager
import hashlib
import itertools
import io
import json
import queue
import threading
from pathlib import Path
import time

import pytest
from tools.check_environment import process, read


def pytest_collection_modifyitems(items):
    # 间接使用环境或玩家夹具的用例同样需要真实制品。
    for item in items:
        if "inputs" in item.fixturenames:
            item.add_marker(pytest.mark.system)


def pytest_addoption(parser):
    parser.addoption("--bundle", help="包含本轮制品的目录")
    parser.addoption("--manifest", help="独立选定的版本清单")
    parser.addoption("--run-dir", help="本轮新的结果目录")
    parser.addoption("--fusion-monitoring", help="为跨 Game 验收启用独立监控，传入已交付的 monitoring/docker 目录")


@pytest.fixture
def advance_time(monkeypatch):
    """离线反例通过读取耗时和休眠推进同一时钟。"""
    now = 0.

    def advance(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(time, "monotonic", lambda: now)
    monkeypatch.setattr(time, "sleep", advance)
    return advance


@pytest.fixture(scope="session")
def inputs(pytestconfig):
    def path(option):
        value = pytestconfig.getoption(option)
        if not value:
            raise pytest.UsageError(f"需要 {option}")
        return Path(value).resolve()
    manifest, bundle, run = path("--manifest"), path("--bundle"), path("--run-dir")
    run.mkdir(mode=0o700, parents=True)
    raw = manifest.read_bytes()
    selected = json.loads(raw)
    for name in ("clusterctl", "txbot", "program.tar.gz"):
        entry = selected["artifacts"][name]
        assert entry["path"] == name
        with (bundle / name).open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == entry["sha256"], name
    (run / "manifest.json").write_bytes(raw)
    return bundle, run


class Commands:
    def __init__(self, child):
        self.child = child
        self.events = []
        self.ids = itertools.count(1)
        self.pending = set()
        self.results = {}
        self.inbox = None

    def drain_stdout(self):
        # 与服务端取证并行读管道，驱动端仍在用例线程内按 ID 分派。
        self.inbox = queue.Queue(maxsize=256)
        self.failed = threading.Event()

        def pump():
            try:
                with io.BufferedReader(self.child.stdout) as stream:
                    for line in stream:
                        self.inbox.put_nowait(json.loads(line))
            except (ValueError, OSError, queue.Full):
                self.failed.set()
            finally:
                try:
                    self.inbox.put_nowait(None)
                except queue.Full:
                    self.failed.set()

        self.reader = threading.Thread(target=pump, daemon=True)
        self.reader.start()

    def send(self, op, player=None, **fields):
        ident = str(next(self.ids))
        if player is not None:
            fields["player"] = player
        self.child.stdin.write((json.dumps(dict(id=ident, op=op, **fields)) + "\n").encode())
        self.pending.add(ident)
        return ident

    def receive(self, deadline):
        remaining = deadline - time.monotonic()
        assert remaining > 0, "等待进程消息超时"
        if self.inbox is None:
            message = read(self.child, remaining)
        else:
            assert not self.failed.is_set(), "玩家输出溢出或损坏"
            message = self.inbox.get(timeout=remaining)
            assert message is not None, "txbot 提前退出"
        assert time.monotonic() < deadline, "进程消息超出观察期限"
        if message["type"] == "event":
            assert len(self.events) < 2048, "未处理事件过多"
            self.events.append(message)
        else:
            ident = message["id"]
            assert message["type"] == "result" and ident in self.pending and ident not in self.results
            self.results[ident] = message
        return message

    def wait(self, ident, ok=True, deadline=None):
        deadline = time.monotonic() + 60 if deadline is None else deadline
        while ident not in self.results:
            self.receive(deadline)
        assert time.monotonic() < deadline, "进程结果超出观察期限"
        self.pending.remove(ident)
        reply = self.results.pop(ident)
        if ok is None:
            return reply
        assert reply["ok"] is ok, reply.get("error")
        return reply.get("data", reply)

    def request(self, op, *, deadline=None, error=None, **fields):
        deadline = time.monotonic() + 60 if deadline is None else deadline
        assert time.monotonic() < deadline, f"{op} 超出本轮期限"
        reply = self.wait(self.send(op, **fields), ok=None, deadline=deadline)
        if error:
            assert reply["ok"] is False and reply["error"]["code"] == error, (op, reply)
            return error
        assert reply["ok"] is True, (op, reply.get("error"))
        return reply.get("data", reply)


@contextmanager
def running_cluster(inputs, request, extra_options=()):
    bundle, root = inputs
    topology, *options = (request.param,) if isinstance(request.param, str) else request.param
    work = root / request.node.name
    work.mkdir()
    evidence = {}
    args = [bundle / "clusterctl", "up", "--archive", bundle / "program.tar.gz",
            "--topology-file", Path(__file__).parent / "topologies" / (topology + ".json"), "--run-dir", work / "environment", *options, *extra_options]
    try:
        with process(args, work, work / "environment.log") as owner:
            ready = read(owner, 180)
            assert ready["type"] == "ready"
            ctl = Commands(owner)
            try:
                yield ctl, ready, evidence, work
            finally:
                ctl.request("stop")
        assert owner.returncode == 0
        report = json.loads((work / "environment/environment.json").read_text())
        assert report["status"] == "stopped" and all(n["exitCode"] == 0 for n in report["nodes"])
        assert len(report["containers"]) == 4 and all(c["stopped"] for c in report["containers"].values())
        evidence["environmentRunId"] = report["runId"]
    finally:
        (work / "observations.json").write_text(json.dumps(evidence, indent=2) + "\n")

@contextmanager
def players(inputs, ready, work, log="player.log"):
    nodes = ready["nodes"]
    login = next(n["httpUrl"] for n in nodes.values() if n["service"] == "login")
    args = [inputs[0] / "txbot", "--run-mode", "stdio", "--login", login]
    if "arena" in nodes:
        args += ["--battle-config", nodes["arena"]["battleConfig"]]
    with process(args, work, work / log) as child:
        bot = Commands(child)
        bot.drain_stdout()
        try:
            yield bot
        finally:
            bot.request("exit")
            bot.reader.join(5)
            assert not bot.reader.is_alive() and not bot.failed.is_set()
    assert child.returncode == 0


@pytest.fixture
def bot(inputs, cluster):
    with players(inputs, cluster[1], cluster[3]) as driver:
        yield driver


@pytest.fixture
def environment(request, inputs):
    with running_cluster(inputs, request) as (ctl, ready, evidence, work):
        with players(inputs, ready, work) as driver:
            yield driver, ctl, ready, evidence


@pytest.fixture
def cluster(inputs, request):
    with running_cluster(inputs, request) as state:
        yield state


@pytest.fixture
def merge_environment(request, inputs):
    bundle, run = inputs
    entries = json.loads((run / "manifest.json").read_text())["artifacts"]
    snapshot = "merge-config.tar.gz"
    for name in (snapshot, "server-merge", "merge-observe"):
        assert entries[name]["path"] == name
        with (bundle / name).open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == entries[name]["sha256"]
    assert entries[snapshot]["sourceArchiveSHA256"] == entries["program.tar.gz"]["sha256"]
    with running_cluster(inputs, request, ("--config-snapshot", bundle / snapshot)) as state:
        _, ready, observed, _ = state
        installed = ready["configSnapshot"]
        assert installed == {k: entries[snapshot][k] for k in ("sha256", "sourceArchiveSHA256", "version")}
        observed["configSnapshot"] = installed
        yield state

"""本机诊断轮的 OTLP/HTTP 接收端。仅保留关联 Ping 所需的标识与时间。"""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import math
from threading import Thread
import time

from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest


class Traces:
    def __init__(self):
        self.games = set()
        self.roots = {}
        self.children = {}
        self.batches = self.spans = self.errors = self.duplicates = 0
        self.stats = {}

    def accept(self, body):
        request = ExportTraceServiceRequest.FromString(body)
        self.batches += 1
        for resource in request.resource_spans:
            service = next((a.value.string_value for a in resource.resource.attributes
                            if a.key == "service.name"), "")
            for scope in resource.scope_spans:
                self.spans += len(scope.spans)
                if service not in self.games:
                    continue
                for span in scope.spans:
                    if not (len(span.trace_id) == 16 and len(span.span_id) == 8
                            and any(span.trace_id) and any(span.span_id)):
                        self.errors += 1
                        continue
                    if span.name == "Gate System_Ping" and not span.parent_span_id:
                        key = service, span.trace_id, span.span_id
                        if key in self.roots:
                            self.duplicates += 1
                        self.roots[key] = span.start_time_unix_nano
                    elif span.name == "Role.Ping" and span.span_id != span.parent_span_id:
                        key = service, span.trace_id, span.parent_span_id
                        self.children.setdefault(key, []).append(span.start_time_unix_nano)

    def result(self, group, start_ns, end_ns, sent):
        # 同一链可以跨批次、乱序到达，按根开始时间划窗。只在接收线程退出后清点。
        roots = [k for k, start in self.roots.items() if start_ns <= start < end_ns]
        paired = sum(len(self.children.get(k, ())) == 1 for k in roots)
        orphans = sum(start_ns <= t < end_ns for k, times in self.children.items() if k not in self.roots for t in times)
        self.stats.update(batches=self.batches, spans=self.spans, errors=self.errors,
                          roots=len(roots), paired=paired, missing=sum(k not in self.children for k in roots), orphans=orphans,
                          duplicateRoots=self.duplicates, observedRatio=len(roots)/sent if sent else None)
        if self.errors or (group != "C" and self.batches):
            raise ValueError("Trace 接收异常或未启用组出现上报")
        if group == "C":
            if not roots or len(roots) != paired or self.duplicates or orphans:
                raise ValueError("Game 窗内 Ping 父子链缺失或重复")
            # 仅筛出明显偏离，实收比例不能证明导出无丢弃。
            if abs(len(roots) - sent*.01) > 5 * math.sqrt(sent*.01*.99):
                raise ValueError("Ping 根数明显偏离 1% 抽样")
        return self.stats

    @contextmanager
    def listen(self):
        traces = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 2

            def do_POST(self):
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if (self.path != "/v1/traces" or self.headers.get_content_type() != "application/x-protobuf"
                            or not 0 < size <= 4 << 20):
                        raise ValueError
                    body = self.rfile.read(size)
                    if len(body) != size:
                        raise ValueError
                    traces.accept(body)
                except (ValueError, DecodeError, OSError):
                    traces.errors += 1
                    self.send_error(400)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/x-protobuf")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *_):
                pass

        def serve():
            start = time.thread_time()
            server.serve_forever(poll_interval=.05)
            self.stats["receiverCPUSeconds"] = time.thread_time() - start

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=serve, name="bench-otlp")
            thread.start()
            try:
                yield server.server_port
            finally:
                server.shutdown()
                thread.join()

"""A scriptable fake, OpenAI-compatible streaming LLM server (SSE).

Why a *fake* server is decisive: real gateways often make timeout guards
untestable. The canonical trap — response headers and the first SSE frame
arrive in the same packet, so a first-token timeout can never fire no
matter what you configure. Against a real gateway you cannot tell
"guard broken" from "traffic shape makes the guard unreachable". A fake
server creates any shape on demand, so a guard can be verified in both
directions (fires when it must, stays silent when it must).

Zero dependencies: stdlib threading HTTP server, SSE responses.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SHAPES = (
    "healthy",  # normal streaming answer
    "header-then-silent",  # headers + heartbeats, then silence before first token
    "empty-delta-heartbeat",  # empty content deltas first (reproduces decorative ft-timeouts)
    "midstream-stall",  # some tokens, then a stall mid-answer
    "immediate-error",  # HTTP 500 before any stream
)


class MockLLM:
    """Context-managed fake server: ``with MockLLM(shape=...) as llm: ...``.

    Attributes after ``start()``:
        base_url — e.g. ``http://127.0.0.1:52341/v1``
        port     — the chosen port
    """

    def __init__(
        self,
        *,
        shape: str = "healthy",
        first_token_delay: float = 3.0,
        heartbeats: int = 2,
        tokens: int = 5,
        stall_after: int = 2,
        stall_seconds: float = 3.0,
    ):
        if shape not in SHAPES:
            raise ValueError(f"unknown shape {shape!r}; choose from {SHAPES}")
        self.shape = shape
        self.first_token_delay = first_token_delay
        self.heartbeats = heartbeats
        self.tokens = tokens
        self.stall_after = stall_after
        self.stall_seconds = stall_seconds
        self.base_url = None
        self.port = None
        self._server = None
        self._thread = None

    def __enter__(self) -> "MockLLM":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    def start(self) -> str:
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        return self.base_url

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def _sse(self, handler, payload: dict) -> None:
        handler.wfile.write(b"data: " + json.dumps(payload).encode() + b"\n\n")
        handler.wfile.flush()

    def _stream(self, handler) -> None:
        send_headers = handler.send_response
        send_headers(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Cache-Control", "no-cache")
        handler.end_headers()

        if self.shape == "empty-delta-heartbeat":
            # The gateway trap: assistant-role frames with empty content
            # arrive before any real token. A first-token guard that
            # counts "first data line" instead of "first real content"
            # measures ~zero here — the decorative-knob bug.
            for _ in range(self.heartbeats):
                self._sse(handler, {"choices": [{"delta": {"role": "assistant", "content": ""}}]})

        if self.shape == "header-then-silent":
            time.sleep(self.first_token_delay)

        for i in range(self.tokens):
            self._sse(handler, {"choices": [{"delta": {"content": f"token{i} "}}]})
            if self.shape == "midstream-stall" and i + 1 == self.stall_after:
                time.sleep(self.stall_seconds)

        handler.wfile.write(b"data: [DONE]\n\n")
        handler.wfile.flush()

    def _make_handler(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:  # keep test output clean
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                self.rfile.read(length)
                if outer.shape == "immediate-error":
                    body = json.dumps({"error": {"message": "mocked upstream failure"}}).encode()
                    self.send_response(500)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                outer._stream(self)

        return Handler

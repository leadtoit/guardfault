"""The fake SSE LLM server: each shape reproduces a traffic pattern that
makes some timeout guard untestable against a real gateway."""

from __future__ import annotations

import http.client
import json
import time

from guardfault.mock_llm import MockLLM


def _post(llm):
    conn = http.client.HTTPConnection("127.0.0.1", llm.port, timeout=10)
    conn.request(
        "POST",
        "/v1/chat/completions",
        json.dumps({"model": "mock", "stream": True}),
        {"Content-Type": "application/json"},
    )
    return conn


def _read_data_lines(resp, limit=32):
    lines = []
    while len(lines) < limit:
        raw = resp.readline()
        if not raw:
            break
        if raw.startswith(b"data: "):
            lines.append(raw[6:].strip())
        if lines and lines[-1] == b"[DONE]":
            break
    return lines


def test_healthy_shape_streams_tokens_and_finishes():
    with MockLLM(shape="healthy", tokens=3) as llm:
        conn = _post(llm)
        resp = conn.getresponse()
        assert resp.status == 200
        lines = _read_data_lines(resp)
        assert lines[-1] == b"[DONE]"
        payloads = [json.loads(x) for x in lines[:-1]]
        assert [p["choices"][0]["delta"]["content"] for p in payloads] == [
            "token0 ", "token1 ", "token2 ",
        ]


def test_header_then_silent_delays_the_first_frame():
    # the shape that makes first-token guards testable: headers arrive
    # immediately, the first real frame does not
    with MockLLM(shape="header-then-silent", first_token_delay=0.4) as llm:
        conn = _post(llm)
        resp = conn.getresponse()
        t0 = time.monotonic()
        first = resp.readline()
        elapsed = time.monotonic() - t0
        assert first.startswith(b"data:")
        assert elapsed >= 0.35


def test_empty_delta_heartbeat_reproduces_decorative_ft_timeouts():
    # empty assistant-role frames first: a guard counting "first data
    # line" measures ~zero here — the decorative-knob bug, on demand
    with MockLLM(shape="empty-delta-heartbeat", heartbeats=2, tokens=1) as llm:
        conn = _post(llm)
        resp = conn.getresponse()
        lines = _read_data_lines(resp)
        payloads = [json.loads(x) for x in lines if x != b"[DONE]"]
        contents = [p["choices"][0]["delta"].get("content") for p in payloads]
        assert contents[0] == ""
        assert contents[1] == ""
        assert contents[2] == "token0 "


def test_midstream_stall_delays_a_middle_frame():
    with MockLLM(shape="midstream-stall", stall_after=1, stall_seconds=0.4, tokens=3) as llm:
        conn = _post(llm)
        resp = conn.getresponse()
        t0 = time.monotonic()
        _read_data_lines(resp)
        total = time.monotonic() - t0
        assert total >= 0.35  # the stall shows up in the middle of the stream


def test_immediate_error_returns_500():
    with MockLLM(shape="immediate-error") as llm:
        conn = _post(llm)
        resp = conn.getresponse()
        assert resp.status == 500
        body = json.loads(resp.read())
        assert "error" in body

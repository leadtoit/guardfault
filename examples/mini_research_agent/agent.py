"""A miniature research-chat agent — guardfault's running example.

It has the two guards every real agent has: a planning budget and a
streaming-answer budget. Both read their budget through guard_seconds at
the moment they use it, so armed injection can prove the guards actually
fire — and that a mocked failure looks exactly like a real one.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from http.client import HTTPConnection
from typing import Optional, Union
from urllib.parse import urlparse

from guardfault import FaultController, RequestMark, guard_seconds


@dataclass
class AgentConfig:
    plan_s: Optional[float] = 2.0
    answer_s: Optional[float] = 8.0
    model_base_url: str = "http://127.0.0.1:8080/v1"


def ops_clamp(v: float) -> float:
    """A typical ops clamp: every answer budget is bounded to [0.1, 30]."""
    return min(30.0, max(0.1, float(v)))


def _apply(coro, budget: float):
    """Honour the three-state semantics of a budget.

    ``0`` means the gate is closed and ``-1`` means unlimited, so the
    guard is skipped in those cases; otherwise the real mechanism
    (``asyncio.wait_for``) does the timing — and the failing.
    """
    if budget == 0 or budget == -1:
        return coro
    return asyncio.wait_for(coro, budget)


def _blocking_stream(base_url: str, plan: str) -> str:
    parsed = urlparse(base_url)
    conn = HTTPConnection(parsed.hostname, parsed.port, timeout=60)
    conn.request(
        "POST",
        f"{parsed.path}/chat/completions",
        json.dumps({"stream": True}),
        {"Content-Type": "application/json"},
    )
    resp = conn.getresponse()
    chunks = []
    while True:
        line = resp.readline()
        if not line:
            break
        if not line.startswith(b"data: "):
            continue
        payload = line[6:].strip()
        if payload == b"[DONE]":
            break
        delta = json.loads(payload)["choices"][0]["delta"]
        chunks.append(delta.get("content") or "")
    return "".join(chunks)


class MiniResearchAgent:
    def __init__(
        self,
        config: AgentConfig,
        controller: Optional[FaultController] = None,
    ):
        self.config = config
        self.controller = controller

    async def _plan(self, question: str) -> str:
        await asyncio.sleep(0.05)  # pretend to think
        return f"plan for: {question}"

    async def run(self, question: str, request: Optional[RequestMark] = None) -> str:
        # Guard 1: planning budget (reads its budget at the moment of use)
        plan_budget = guard_seconds(
            key="plan_s",
            configured=self.config.plan_s,
            default=5.0,
            controller=self.controller,
            request=request,
        )
        plan = await _apply(self._plan(question), plan_budget)

        # Guard 2: streaming-answer budget, with the ops clamp (rule R3)
        answer_budget = guard_seconds(
            key="answer_s",
            configured=self.config.answer_s,
            default=30.0,
            clamp=ops_clamp,
            controller=self.controller,
            request=request,
        )
        answer = await _apply(
            asyncio.to_thread(_blocking_stream, self.config.model_base_url, plan),
            answer_budget,
        )
        return answer

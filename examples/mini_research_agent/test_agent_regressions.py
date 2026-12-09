"""End-to-end demonstrations against the mini research agent.

These are the tests you copy into your own project: prove the guard
fires when armed, prove it never fires when the gates say no, and prove
the mocked failure matches the real failure.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from guardfault import FaultController, RequestMark
from guardfault.mock_llm import MockLLM
from guardfault.testing import assert_fires_like_real_timeout

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent import AgentConfig, MiniResearchAgent  # noqa: E402


def _run(config, controller=None, request=None):
    return asyncio.run(MiniResearchAgent(config, controller).run("survey the literature", request))


def test_injection_makes_the_answer_guard_fire():
    # real LLM latency is 0.8s; the armed plan collapses answer_s=8.0 to
    # 0.2s at the read point -> wait_for raises the REAL timeout exception
    with MockLLM(shape="header-then-silent", first_token_delay=0.8) as llm:
        config = AgentConfig(model_base_url=llm.base_url, answer_s=8.0)
        ctl = FaultController(enabled=True, env="dev").arm("answer_s", 0.2)
        with pytest.raises(asyncio.TimeoutError):
            _run(config, ctl, RequestMark(marked=True))
        assert len(ctl.engaged) == 1
        assert ctl.engaged[0].configured == 8.0
        assert ctl.engaged[0].effective_seconds == 0.2


def test_mocked_fails_like_real():
    # R4 end to end: the real run uses a genuinely small timeout; the
    # mocked run uses the production value plus injection. Same exception.
    with MockLLM(shape="header-then-silent", first_token_delay=0.8) as llm:
        base = llm.base_url

        def real():
            _run(AgentConfig(model_base_url=base, answer_s=0.2))

        def mocked():
            ctl = FaultController(enabled=True, env="dev").arm("answer_s", 0.2)
            _run(AgentConfig(model_base_url=base, answer_s=8.0), ctl, RequestMark(marked=True))

        exc = assert_fires_like_real_timeout(real=real, mocked=mocked)
        assert isinstance(exc, asyncio.TimeoutError)


def test_unmarked_request_is_never_injected():
    # the gate-closed path, against a live agent: armed plans must not
    # leak into traffic that did not ask for them
    with MockLLM(shape="healthy", tokens=2) as llm:
        config = AgentConfig(model_base_url=llm.base_url, plan_s=2.0, answer_s=8.0)
        ctl = (
            FaultController(enabled=True, env="dev")
            .arm("plan_s", 0.001)
            .arm("answer_s", 0.001)
        )
        answer = _run(config, ctl, RequestMark(marked=False))
        assert "token0" in answer  # the turn completed normally
        assert ctl.engaged == []
        assert len(ctl.refusals) == 2
        assert all(r.reason == "request not marked" for r in ctl.refusals)


def test_closed_gate_cannot_be_injected():
    # plan_s=0 means the gate is closed: the plan runs unguarded and the
    # armed plan must refuse — injection never revives a closed gate
    with MockLLM(shape="healthy", tokens=1) as llm:
        ctl = FaultController(enabled=True, env="dev").arm("plan_s", 0.001)
        answer = _run(AgentConfig(model_base_url=llm.base_url, plan_s=0), ctl, RequestMark(marked=True))
        assert "token0" in answer  # the turn completed, plan unguarded
        assert ctl.engaged == []
        assert "closed gate" in ctl.refusals[0].reason


def test_controller_disabled_is_a_full_pass_through():
    with MockLLM(shape="healthy", tokens=1) as llm:
        config = AgentConfig(model_base_url=llm.base_url, plan_s=2.0, answer_s=8.0)
        ctl = FaultController(enabled=False, env="dev").arm("answer_s", 0.001)
        answer = _run(config, ctl, RequestMark(marked=True))
        assert "token0" in answer
        assert len(ctl.refusals) == 1

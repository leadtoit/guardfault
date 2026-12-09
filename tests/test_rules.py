"""The four injection rules + the three-gate path, as pinned test cases.

Every test here guards against a real production failure mode. If you
change the injector, these are the nails that must stay green.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from guardfault import (
    EPS_FLOOR,
    ConfigState,
    FaultController,
    RequestMark,
    classify,
    guard_seconds,
)
from guardfault.testing import assert_fires_like_real_timeout


# --- R1: an injected budget is always positive -----------------------------


def test_r1_injected_budget_is_floored_at_epsilon():
    # arming 0 must not collapse the budget to 0: in most guard families
    # 0 means "gate closed" — a zero-budget injection would silently open
    # the gate while the test still reports green (the false-negative trap)
    ctl = FaultController(enabled=True, env="dev").arm("plan_s", 0)
    out = guard_seconds(
        key="plan_s", configured=15.0, default=30.0,
        controller=ctl, request=RequestMark(marked=True),
    )
    assert out == EPS_FLOOR
    assert ctl.engaged[0].effective_seconds == EPS_FLOOR


def test_r1_negative_effective_seconds_also_floored():
    ctl = FaultController(enabled=True, env="dev").arm("plan_s", -5)
    out = guard_seconds(
        key="plan_s", configured=15.0, default=30.0,
        controller=ctl, request=RequestMark(marked=True),
    )
    assert out == EPS_FLOOR


def test_r1_positive_plan_honoured_verbatim():
    ctl = FaultController(enabled=True, env="dev").arm("plan_s", 0.5)
    out = guard_seconds(
        key="plan_s", configured=15.0, default=30.0,
        controller=ctl, request=RequestMark(marked=True),
    )
    assert out == 0.5


# --- R2: injection never revives a closed gate -----------------------------


@pytest.mark.parametrize(
    "configured,expect",
    [
        (0, 0.0),     # OFF: closed
        (-1, -1.0),   # UNLIMITED: no budget to shorten
        (None, 30.0),  # ABSENT: built-in default, value unknown
    ],
)
def test_r2_closed_gates_never_injected(configured, expect):
    ctl = FaultController(enabled=True, env="dev").arm("plan_s", 0.001)
    out = guard_seconds(
        key="plan_s", configured=configured, default=30.0,
        controller=ctl, request=RequestMark(marked=True),
    )
    assert out == expect
    assert ctl.engaged == []
    assert len(ctl.refusals) == 1


def test_r2_refusal_reasons_are_precise():
    cases = [
        (0, "closed gate"),
        (-1, "no budget to shorten"),
        (None, "would lie"),
    ]
    for configured, needle in cases:
        ctl = FaultController(enabled=True, env="dev").arm("plan_s", 0.001)
        guard_seconds(
            key="plan_s", configured=configured, default=30.0,
            controller=ctl, request=RequestMark(marked=True),
        )
        assert needle in ctl.refusals[0].reason


def test_r2_closed_gate_stays_closed_even_when_armed():
    # the killer scenario: if injection could turn a closed gate into a
    # firing one, operators would read "gate closed" as "timeout verified"
    ctl = FaultController(enabled=True, env="dev").arm("frame_idle_s", 0.001)
    out = guard_seconds(
        key="frame_idle_s", configured=0, default=5.0,
        controller=ctl, request=RequestMark(marked=True),
    )
    assert out == 0.0
    assert ctl.engaged == []


# --- R3: injection happens after every clamp -------------------------------


def _ops_clamp(v):
    return min(15.0, max(2.0, float(v)))


def test_r3_clamp_applied_before_injection_decision():
    # without injection, the guard sees the clamped value, not the raw config
    ctl = FaultController(enabled=True, env="dev")  # nothing armed: pass-through
    out = guard_seconds(
        key="answer_s", configured=30.0, default=30.0,
        controller=ctl, request=RequestMark(marked=True), clamp=_ops_clamp,
    )
    assert out == 15.0


def test_r3_injected_budget_survives_the_clamp():
    # the injected budget is NOT clamped: 0.3 stays 0.3 even though the
    # ops clamp has a floor of 2.0 — otherwise a small plan would be
    # silently re-inflated and never fire
    ctl = FaultController(enabled=True, env="dev").arm("answer_s", 0.3)
    out = guard_seconds(
        key="answer_s", configured=30.0, default=30.0,
        controller=ctl, request=RequestMark(marked=True), clamp=_ops_clamp,
    )
    assert out == 0.3


def test_r3_clamp_onto_sentinel_warns_and_closes(caplog):
    # the int(0.5) -> 0 trap: a clamp mapping a SET value onto a sentinel
    # silently opens the gate; guardfault warns on exactly that shape
    ctl = FaultController(enabled=True, env="dev")
    with caplog.at_level(logging.WARNING, logger="guardfault"):
        out = guard_seconds(
            key="frame_idle_s", configured=0.5, default=5.0,
            controller=ctl, clamp=lambda v: float(int(v)),
        )
    assert out == 0.0
    assert any("sentinel" in r.getMessage() for r in caplog.records)


def test_r3_clamp_result_is_reclassified():
    # after clamping, the state is re-derived: a clamp onto -1 means
    # UNLIMITED, not "a small budget"
    ctl = FaultController(enabled=True, env="dev").arm("answer_s", 0.3)
    out = guard_seconds(
        key="answer_s", configured=30.0, default=30.0,
        controller=ctl, request=RequestMark(marked=True),
        clamp=lambda v: -1.0,
    )
    assert out == -1.0
    assert ctl.engaged == []


# --- R4: mocked fires like real --------------------------------------------


def _slow():
    async def slow():
        await asyncio.sleep(1.0)
    return slow()


def test_r4_mocked_fires_same_exception_as_real():
    def real():
        asyncio.run(asyncio.wait_for(_slow(), 0.05))

    ctl = FaultController(enabled=True, env="dev").arm("answer_s", 0.05)

    def mocked():
        async def go():
            budget = guard_seconds(
                key="answer_s", configured=10.0, default=30.0,
                controller=ctl, request=RequestMark(marked=True),
            )
            await asyncio.wait_for(_slow(), budget)
        asyncio.run(go())

    exc = assert_fires_like_real_timeout(real=real, mocked=mocked)
    assert isinstance(exc, asyncio.TimeoutError)


def test_r4_real_run_must_actually_raise():
    # the helper refuses a fake comparison: if the "real" run completes,
    # there is nothing for the mocked run to match
    def real():
        return "completed"

    def mocked():
        raise RuntimeError("anything")

    with pytest.raises(AssertionError, match="did not raise"):
        assert_fires_like_real_timeout(real=real, mocked=mocked)


def test_r4_different_exception_shape_is_red():
    # the pytest.raises(Exception) anti-pattern, caught: a NameError on
    # the mocked path must not pass as "the timeout fired"
    def real():
        asyncio.run(asyncio.wait_for(_slow(), 0.05))

    def mocked():
        raise RuntimeError("mock path raised something else")

    with pytest.raises(AssertionError, match="failure shape"):
        assert_fires_like_real_timeout(real=real, mocked=mocked)


# --- the three gates: always test the "gate closed" path -------------------
# (this is where new wiring grows bugs, so these paths are pinned here)


@pytest.mark.parametrize(
    "kwargs,marked,needle",
    [
        (dict(enabled=False, env="dev"), True, "controller disabled"),
        (dict(enabled=True, env=None), True, "environment unknown"),
        (dict(enabled=True, env="prod"), True, "not in allow_env"),
        (dict(enabled=True, env="dev"), False, "request not marked"),
    ],
)
def test_every_failing_gate_leaves_a_reason(kwargs, marked, needle):
    ctl = FaultController(**kwargs).arm("plan_s", 0.001)
    out = guard_seconds(
        key="plan_s", configured=15.0, default=30.0,
        controller=ctl, request=RequestMark(marked=marked),
    )
    assert out == 15.0  # untouched
    assert ctl.engaged == []
    assert len(ctl.refusals) == 1
    assert needle in ctl.refusals[0].reason


def test_full_gate_path_engages():
    ctl = FaultController(enabled=True, env="dev").arm("plan_s", 0.2)
    out = guard_seconds(
        key="plan_s", configured=15.0, default=30.0,
        controller=ctl, request=RequestMark(marked=True),
    )
    assert out == 0.2
    assert len(ctl.engaged) == 1
    assert ctl.engaged[0].configured == 15.0
    assert ctl.refusals == []


def test_pass_through_without_armed_plan_records_nothing():
    ctl = FaultController(enabled=True, env="dev")
    out = guard_seconds(
        key="other_guard", configured=7, default=30.0,
        controller=ctl, request=RequestMark(marked=True),
    )
    assert out == 7.0
    assert ctl.engaged == [] and ctl.refusals == []


def test_classify_states():
    assert classify(None) is ConfigState.ABSENT
    assert classify(0) is ConfigState.OFF
    assert classify(-1) is ConfigState.UNLIMITED
    assert classify(0.001) is ConfigState.SET
    assert classify(15) is ConfigState.SET

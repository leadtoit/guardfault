"""The read-point injector: :func:`guard_seconds`.

Four rules, each paid for by a real production incident (see
``docs/methodology.md``):

R1  An injected budget is always positive (floored at ``EPS_FLOOR``).
    A budget of ``0`` means "this gate is closed" in most guard families,
    so a zero-budget injection silently *opens* the gate while the test
    still reports green — the worst kind of false negative.

R2  Injection never revives a closed gate. ``0`` (off), ``-1`` (no
    limit) and absent (built-in default, value unknown) are all refused,
    with a recorded reason. If injection could turn a *closed* gate into
    a firing one, operators would read "gate closed" as "timeout logic
    verified".

R3  Injection happens *after* every clamp. Pass your clamp via ``clamp=``
    so the guard applies it before the injection decision; the injected
    budget itself is never clamped. If a clamp maps a value onto a
    sentinel (``0``/``-1``) — e.g. ``int(0.5) == 0`` — the gate silently
    opens; guardfault warns on that exact shape.

R4  The failure shape must be identical to a real timeout. This is
    achieved by construction, not assertion: guard_seconds only changes
    *the clock*, not the mechanism. Your code keeps raising through
    ``asyncio.wait_for``; :mod:`guardfault.testing` asserts the contract.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional, Union

EPS_FLOOR = 0.001
OFF_SENTINEL = 0
UNLIMITED_SENTINEL = -1

_logger = logging.getLogger("guardfault")


class ConfigState(Enum):
    """The three special states a timeout knob can be in besides SET."""

    SET = "set"  # a real, positive budget
    OFF = "off"  # 0 — the gate is explicitly closed
    UNLIMITED = "unlimited"  # -1 — the gate is explicitly open-ended
    ABSENT = "absent"  # not configured — a built-in default applies


def classify(configured: Union[int, float, None]) -> ConfigState:
    if configured is None:
        return ConfigState.ABSENT
    if configured == OFF_SENTINEL:
        return ConfigState.OFF
    if configured == UNLIMITED_SENTINEL:
        return ConfigState.UNLIMITED
    return ConfigState.SET


@dataclass(frozen=True)
class InjectionPlan:
    key: str
    effective_seconds: float
    note: str = ""


@dataclass
class Engaged:
    key: str
    configured: float
    effective_seconds: float
    ts: float = field(default_factory=time.time)


@dataclass
class Refusal:
    key: str
    reason: str
    ts: float = field(default_factory=time.time)


@dataclass
class RequestMark:
    """Per-request marker — the analog of a prod ``extra.debug`` flag.

    Injection requires an explicitly marked request so that an armed
    controller can never leak into unmarked traffic (including traffic
    from other people sharing the environment).
    """

    marked: bool = False


class FaultController:
    """Arms injection plans and gates them on three layers.

    All three gates must pass for an injection to engage:

    1. ``enabled`` — the controller is explicitly switched on;
    2. environment — ``env`` is known and listed in ``allow_env``;
    3. request — the current request carries ``RequestMark(marked=True)``.

    A refused injection always records *why* (see ``controller.refusals``);
    an engaged one records the before/after numbers (see
    ``controller.engaged``). Both are assertion-grade: your tests should
    read them instead of parsing logs.
    """

    def __init__(
        self,
        *,
        enabled: bool = False,
        allow_env: tuple = ("dev", "test"),
        env: Optional[str] = None,
    ):
        self.enabled = enabled
        self.allow_env = set(allow_env)
        # Unknown env refuses by default: explicit beats ambient.
        self.env = env
        self._armed: dict = {}
        self.engaged: list = []
        self.refusals: list = []

    def arm(self, key: str, effective_seconds: float, note: str = "") -> "FaultController":
        self._armed[key] = InjectionPlan(key, float(effective_seconds), note)
        return self

    def disarm(self, key: str) -> None:
        self._armed.pop(key, None)

    def clear(self) -> None:
        self._armed.clear()
        self.engaged.clear()
        self.refusals.clear()


def guard_seconds(
    *,
    key: str,
    configured: Union[int, float, None],
    default: float,
    controller: Optional[FaultController] = None,
    request: Optional[RequestMark] = None,
    clamp: Optional[Callable[[float], float]] = None,
) -> float:
    """Return the budget a timeout guard should honour, in seconds.

    Call this at the exact moment your guard reads its budget — after
    every override/clamp — and pass what it would have used:

    - ``configured``: the config value *after* overrides, or ``None``
      when unconfigured (``default`` is then your built-in constant);
    - ``clamp``: your ops clamp (``min(15, max(2, v))``-style), applied
      before the injection decision;
    - ``controller``/``request``: the fault gates; without an armed plan
      this function is a pass-through and records nothing.

    The returned budget flows straight into your existing mechanism
    (``asyncio.wait_for(coro, budget)``), so the failure shape is the
    real one by construction (R4).
    """
    state = classify(configured)
    value = float(configured) if state is ConfigState.SET else configured

    # R3: clamp before the injection decision; the injected budget below
    # is deliberately *not* clamped.
    if clamp is not None and state is ConfigState.SET:
        clamped = float(clamp(value))
        if clamped != value and classify(clamped) is not ConfigState.SET:
            # The int(0.5) -> 0 trap: a clamp silently opened the gate.
            _logger.warning(
                "guardfault: clamp mapped %s=%s to sentinel %r; the gate is now effectively closed",
                key,
                configured,
                clamped,
            )
        value = clamped
        state = classify(clamped)

    plan = controller._armed.get(key) if controller is not None else None
    if plan is not None:
        reason = _injection_refusal_reason(controller, request, state)
        if reason is None:
            # R1: an injected budget is always positive.
            effective = max(EPS_FLOOR, plan.effective_seconds)
            engaged = Engaged(key=key, configured=float(value), effective_seconds=effective)
            controller.engaged.append(engaged)
            _logger.info(
                "timeout_mock_engaged key=%s configured=%s effective=%s",
                key,
                engaged.configured,
                effective,
            )
            return effective
        refusal = Refusal(key=key, reason=reason)
        controller.refusals.append(refusal)
        _logger.info("timeout_mock_refused key=%s reason=%s", key, reason)

    if state is ConfigState.OFF:
        return float(OFF_SENTINEL)
    if state is ConfigState.UNLIMITED:
        return float(UNLIMITED_SENTINEL)
    if state is ConfigState.ABSENT:
        return float(default)
    return float(value)


def _injection_refusal_reason(
    controller: FaultController,
    request: Optional[RequestMark],
    state: ConfigState,
) -> Optional[str]:
    """First failing gate, or None when injection may proceed.

    Order matters: environment/ownership gates come before state checks,
    so the reason tells you whose fault it is before telling you the
    guard's own shape.
    """
    if not controller.enabled:
        return "controller disabled"
    if controller.env is None:
        return "environment unknown: pass FaultController(env=...) explicitly"
    if controller.env not in controller.allow_env:
        return f"environment '{controller.env}' not in allow_env"
    if request is None or not request.marked:
        return "request not marked"
    if state is ConfigState.OFF:
        return "guard is OFF (0): injection must not revive a closed gate"
    if state is ConfigState.UNLIMITED:
        return "guard is UNLIMITED (-1): there is no budget to shorten"
    if state is ConfigState.ABSENT:
        return "guard ABSENT: the built-in default is unknown, an injected budget would lie about it"
    return None

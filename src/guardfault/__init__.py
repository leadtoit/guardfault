"""Read-point fault injection and timeout-guard audits for LLM agent runtimes.

The design rules live in ``docs/methodology.md``; the one-line summary:

Do not inject by rewriting configuration. Inject at the exact moment a
guard reads its budget (:func:`guard_seconds`), and keep the real failure
mechanism (``asyncio.wait_for`` and friends) doing the failing — so a
mocked timeout raises the same exception, with the same partial output,
as a real one.
"""

from .injector import (
    EPS_FLOOR,
    ConfigState,
    Engaged,
    FaultController,
    InjectionPlan,
    Refusal,
    RequestMark,
    classify,
    guard_seconds,
)

__version__ = "0.1.0"

__all__ = [
    "EPS_FLOOR",
    "ConfigState",
    "Engaged",
    "FaultController",
    "InjectionPlan",
    "Refusal",
    "RequestMark",
    "classify",
    "guard_seconds",
    "__version__",
]

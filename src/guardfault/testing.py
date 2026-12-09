"""Assertion-grade helpers for the R4 contract: mocked fires like real.

The anti-pattern this module exists for: a test suite where a handful of
cases use ``pytest.raises(Exception)`` — then a broken guard (a NameError
on an untouched path, say) counts as "the timeout fired". False green.

``assert_fires_like_real_timeout`` forces you to run the *real* failure
once (a tiny, real timeout) and then prove the mocked run fails with the
*same exception type*. Same type, same shape — or the test is red.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Callable, Optional


@dataclass
class Outcome:
    exception: Optional[BaseException] = None
    returned: object = None


def _capture(fn: Callable) -> Outcome:
    outcome = Outcome()
    try:
        result = fn()
        if asyncio.iscoroutine(result):
            result = asyncio.run(result)
        outcome.returned = result
    except Exception as e:  # noqa: BLE001 — capturing the failure IS the point
        outcome.exception = e
    return outcome


def assert_fires_like_real_timeout(*, real: Callable, mocked: Callable) -> BaseException:
    """Prove a mocked timeout fails identically to a real one.

    ``real`` and ``mocked`` are zero-argument callables (sync, or async
    functions/coroutines) that are *expected to raise*. ``real`` runs the
    same guard with a genuinely small timeout; ``mocked`` runs it with
    the production value plus an armed injection.

    Raises AssertionError when the mocked run does not raise, or raises
    a different exception type than the real run. Returns the real
    exception for further shape assertions (message, error code, ...).
    """
    real_out = _capture(real)
    if real_out.exception is None:
        raise AssertionError(
            "the real run did not raise — it must exercise a genuine, tiny timeout; "
            "otherwise there is nothing for the mocked run to match"
        )
    mocked_out = _capture(mocked)
    if mocked_out.exception is None:
        raise AssertionError(
            f"the mocked run did not raise; expected {type(real_out.exception).__name__} "
            "(a mocked timeout that does not fire is a false green)"
        )
    if type(mocked_out.exception) is not type(real_out.exception):
        raise AssertionError(
            "injection changed the failure shape: "
            f"real raised {type(real_out.exception).__name__}, "
            f"mocked raised {type(mocked_out.exception).__name__}"
        )
    return real_out.exception

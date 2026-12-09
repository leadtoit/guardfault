# guardfault

**Your agent has 20 timeout knobs. Have you verified even one of them actually fires?**

A true story from a production research-chat agent: a first-token timeout
guard sat in the config for months, "protecting" every turn — but the model
gateway sent the response headers and the first SSE frame in the same packet,
so the guard measured ~zero every time. **The gate never fired. Not once.**
Configuration said "on duty"; reality said otherwise.

`guardfault` makes that class of bug testable, in two ways:

1. **Read-point fault injection** — inject timeouts *at the moment a guard
   reads its budget*, not by rewriting configuration, so a mocked timeout
   fails **identically** to a real one (same exception, same error code,
   same partial output).
2. **Static config audit** — scan your timeout configuration for the shapes
   that hide dead gates: special-state values, type confusion, misplaced
   keys, cross-environment drift.

```
$ pip install guardfault            # zero dependencies, Python 3.9+
$ guardfault audit ./configs/       # find suspicious timeout knobs
$ guardfault mock-llm --shape header-then-silent --first-token-delay 3
```

[中文文档](README.zh-CN.md)

---

## Why "inject at the read point"?

The obvious approach — set the timeout to `0.001` in config — is a trap,
paid for in production:

| What goes wrong | What you get |
|---|---|
| `0` usually means **"gate closed"**, not "instant timeout" | the test passes, but the guard was simply disabled — a false green |
| your ops clamp (`min(15, max(2, v))`) quietly turns `0.001` into `2.0` | the guard fires 2s later; the test's timing assumptions are wrong |
| the guard is unconfigured (`None`) and a built-in default applies | you cannot inject what you cannot see |
| `pytest.raises(Exception)` somewhere in the suite | a `NameError` on the mocked path counts as "the timeout fired" |

`guard_seconds` is called *where the guard reads its budget* and enforces
four rules, each backed by a real incident (see
[docs/methodology.md](docs/methodology.md)):

- **R1 — injected budgets are always positive** (floored at `EPS_FLOOR`).
  A budget of `0` opens most gates; a zero-budget injection is the worst
  kind of false negative.
- **R2 — injection never revives a closed gate.** `0` (OFF), `-1`
  (UNLIMITED) and absent (built-in default) are refused, with a recorded
  reason. If injection could turn a closed gate into a firing one,
  operators would read "gate closed" as "timeout verified".
- **R3 — injection happens after every clamp.** Pass your clamp to
  `guard_seconds(clamp=...)`; the injected budget itself is never clamped.
  A clamp that maps a value onto a sentinel (`int(0.5) == 0`) triggers a
  warning — that shape has silently disabled real guards.
- **R4 — mocked fires like real, by construction.** `guard_seconds` only
  changes the *clock*, never the mechanism. Your code keeps failing
  through `asyncio.wait_for`; `assert_fires_like_real_timeout` proves the
  mocked failure has the same exception type as a genuine one.

## Quickstart

Wrap every timeout guard with one call:

```python
from guardfault import FaultController, RequestMark, guard_seconds

budget = guard_seconds(
    key="answer_s",            # the config knob this guard reads
    configured=config.answer_s,  # after overrides — what the guard would use
    default=30.0,              # your built-in constant when unconfigured
    clamp=ops_clamp,           # your min/max clamps (applied before injection)
    controller=controller,     # optional fault gates
    request=request,           # optional per-request marker
)
answer = await asyncio.wait_for(stream_answer(...), budget)  # real mechanism does the failing
```

In tests, arm a plan and prove the guard fires like a real timeout:

```python
from guardfault import FaultController, RequestMark
from guardfault.testing import assert_fires_like_real_timeout

def test_answer_guard_fires_like_real():
    def real():
        run_agent(answer_s=0.2)            # a genuine, tiny timeout

    def mocked():
        ctl = FaultController(enabled=True, env="dev").arm("answer_s", 0.2)
        run_agent(answer_s=8.0, controller=ctl, request=RequestMark(marked=True))

    assert_fires_like_real_timeout(real=real, mocked=mocked)
```

The three gates (controller `enabled` → environment allow-list → request
marker) mean an armed plan can never leak into unmarked traffic. A full
walk-through lives in
[`examples/mini_research_agent/`](examples/mini_research_agent/).

## The fake LLM: shapes real gateways won't produce

Real gateways often make guards *untestable* — e.g. headers and the first
SSE frame arrive in one packet, so a first-token timeout can never fire and
you can't tell "guard broken" from "traffic makes it unreachable". The fake
server produces any shape on demand:

```bash
$ guardfault mock-llm --shape header-then-silent --first-token-delay 3
$ guardfault mock-llm --shape empty-delta-heartbeat   # reproduces the decorative-ft-timeout trap
$ guardfault mock-llm --shape midstream-stall --stall-seconds 5
```

Shapes: `healthy` · `header-then-silent` · `empty-delta-heartbeat` ·
`midstream-stall` · `immediate-error`.

## Audit: find the dead knobs

```bash
$ guardfault audit ./configs/
[MEDIUM] prod.yaml :: chat-agent.memory.recall_timeout_s = 0 — timeout key holds 0 — usually 'gate closed' (OFF)...
[MEDIUM] dev.yaml vs prod.yaml :: plan_timeout_s — same key, different values across files...
[HIGH]   prod.json :: answer_timeout_s = true — boolean in a timeout key...
```

The audit is a *static surface* check: it finds suspicious shapes, not dead
gates at runtime. Proving a knob actually fires needs armed injection
against the running guard — that is what the injector is for.

## Non-goals

- **No online observability** — traces and dashboards are the job of tools
  like Langfuse. guardfault is for *verification*, not monitoring.
- **No network-level chaos** — toxiproxy and friends already own that
  layer. guardfault attaches to *guards* (in-process watchdogs, budgets,
  deadlines), which proxies cannot reach.
- **No framework lock-in** — MVP ships asyncio + OpenAI-compatible SSE.
  Framework adapters are issue-driven.

## Development

```bash
$ pip install -e .[dev]
$ pytest tests examples/mini_research_agent
```

## Status

`0.1.0` — MVP. The core injector, fake server and audit are production-
derived and fully tested. Roadmap: pytest plugin entry point, JSON report
output for CI, more traffic shapes.

MIT licensed. Contributions welcome — especially war stories that became
new rules or new shapes.

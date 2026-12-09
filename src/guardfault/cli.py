"""``guardfault`` command line: mock-llm and audit."""

from __future__ import annotations

import argparse
import sys

from .mock_llm import SHAPES, MockLLM


def _cmd_mock_llm(args) -> int:
    llm = MockLLM(
        shape=args.shape,
        first_token_delay=args.first_token_delay,
        heartbeats=args.heartbeats,
        stall_seconds=args.stall_seconds,
    )
    llm.start()
    print(f"mock LLM ({args.shape}) listening on {llm.base_url}/chat/completions")
    print("point your agent at it and press Ctrl+C to stop")
    try:
        while True:
            import time

            time.sleep(3600)
    except KeyboardInterrupt:
        llm.stop()
        print("\nstopped")
    return 0


def _cmd_audit(args) -> int:
    from .audit import format_findings, scan

    findings = scan(args.paths)
    print(format_findings(findings))
    if any(f.severity == "high" for f in findings):
        return 1
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="guardfault",
        description="Read-point fault injection and timeout-guard audits for LLM agent runtimes",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    m = sub.add_parser("mock-llm", help="serve a scriptable fake streaming LLM")
    m.add_argument("--shape", choices=SHAPES, default="header-then-silent")
    m.add_argument("--first-token-delay", type=float, default=3.0, help="seconds before the first real token")
    m.add_argument("--heartbeats", type=int, default=2, help="empty-delta heartbeat frames to send first")
    m.add_argument("--stall-seconds", type=float, default=3.0, help="midstream-stall duration")
    m.set_defaults(func=_cmd_mock_llm)

    a = sub.add_parser("audit", help="static audit of timeout configuration surfaces")
    a.add_argument("paths", nargs="+", help="config files or directories to scan")
    a.set_defaults(func=_cmd_audit)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

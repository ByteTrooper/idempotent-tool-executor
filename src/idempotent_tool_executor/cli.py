"""Command line: run the duplicate-call or flaky-tool demo."""

from __future__ import annotations

import argparse
import json
import sys
from typing import List, Optional

from .demo import concurrent_duplicates, flaky_tool


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="idempotent-tool-executor",
        description="At-most-once tool execution per idempotency key.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    dup = sub.add_parser("duplicates", help="fire simultaneous calls with one key")
    dup.add_argument("--calls", type=int, default=8)
    dup.add_argument("--delay-ms", type=float, default=50.0)
    dup.add_argument("--json", action="store_true")

    flaky = sub.add_parser("flaky", help="retry a tool that fails, then succeeds")
    flaky.add_argument("--retries", type=int, default=2)
    flaky.add_argument("--fail-times", type=int, default=2)
    flaky.add_argument("--json", action="store_true")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "duplicates":
        try:
            report = concurrent_duplicates(calls=args.calls, delay_ms=args.delay_ms)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(report, indent=2))
            return 0
        print(f"calls: {report['calls']} (all with key 'order-1042')")
        print(f"tool executions: {report['tool_executions']}")
        print(f"responses: {report['responses']}")
        print(f"distinct charged amounts: {report['distinct_charged_amounts']}")
        print(f"elapsed: {report['elapsed_ms']:.0f} ms")
        stats = report["stats"]
        print(
            f"stats: executions={stats['executions']} cache_hits={stats['cache_hits']} "
            f"single_flight_waits={stats['single_flight_waits']}"
        )
        return 0

    if args.command == "flaky":
        try:
            report = flaky_tool(retries=args.retries, fail_times=args.fail_times)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(report, indent=2))
            return 0
        print(f"ok: {report['ok']}")
        if report.get("error"):
            print(f"error: {report['error']}")
        print(f"tool calls: {report['tool_calls']}")
        print(f"attempts recorded: {report['attempts']}")
        stats = report["stats"]
        print(f"retries: {stats['retries']} failures: {stats['failures']}")
        return 0

    print(f"unknown command: {args.command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

"""Small runnable demonstrations: duplicate calls and a flaky tool.

Everything here is synthetic: the "tool" is a local function with a sleep and
a counter, not a real payment or booking API.
"""

from __future__ import annotations

import threading
import time
from typing import Dict, List

from .executor import IdempotentToolExecutor


def concurrent_duplicates(calls: int = 8, delay_ms: float = 50.0) -> Dict[str, object]:
    """Fire `calls` simultaneous calls with one key; the tool should run once."""
    if calls < 1:
        raise ValueError("calls must be >= 1")
    if delay_ms < 0:
        raise ValueError("delay_ms must be >= 0")

    executor = IdempotentToolExecutor(ttl_s=60.0)
    runs = {"count": 0}
    runs_lock = threading.Lock()

    def charge_card(amount: int) -> dict:
        time.sleep(delay_ms / 1000.0)
        with runs_lock:
            runs["count"] += 1
        return {"charged": amount, "currency": "INR"}

    executor.register("charge_card", charge_card)

    results: List[object] = []
    results_lock = threading.Lock()
    barrier = threading.Barrier(calls)

    def worker() -> None:
        barrier.wait()  # make the calls genuinely concurrent
        result = executor.call("charge_card", "order-1042", amount=499)
        with results_lock:
            results.append(result)

    threads = [threading.Thread(target=worker) for _ in range(calls)]
    started = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    values = {result.value["charged"] for result in results}  # type: ignore[union-attr]
    return {
        "calls": calls,
        "tool_executions": runs["count"],
        "responses": len(results),
        "distinct_charged_amounts": len(values),
        "elapsed_ms": elapsed_ms,
        "stats": executor.stats.to_dict(),
    }


def flaky_tool(retries: int = 2, fail_times: int = 2) -> Dict[str, object]:
    """A tool that fails `fail_times` times, then succeeds."""
    if retries < 0:
        raise ValueError("retries must be >= 0")
    if fail_times < 0:
        raise ValueError("fail_times must be >= 0")

    executor = IdempotentToolExecutor(ttl_s=60.0, sleeper=lambda _s: None)
    attempts = {"count": 0}

    def send_email(to: str) -> dict:
        attempts["count"] += 1
        if attempts["count"] <= fail_times:
            raise RuntimeError("smtp timeout")
        return {"sent_to": to, "attempts": attempts["count"]}

    executor.register("send_email", send_email, retries=retries, backoff_s=0.01)
    outcome: Dict[str, object] = {"attempts": attempts["count"]}
    try:
        result = executor.call("send_email", "msg-7", to="ops@example.com")
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        outcome["ok"] = False
        outcome["error"] = f"{type(exc).__name__}: {exc}"
    else:
        outcome["ok"] = True
        outcome["value"] = result.value
        outcome["attempts"] = result.attempts
    outcome["tool_calls"] = attempts["count"]
    outcome["stats"] = executor.stats.to_dict()
    return outcome

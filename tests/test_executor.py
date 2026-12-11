import threading
import unittest

from idempotent_tool_executor.errors import (
    KeyReuseError,
    ToolFailedError,
    UnknownToolError,
)
from idempotent_tool_executor.executor import (
    IdempotentToolExecutor,
    fingerprint,
)


class FakeClock:
    def __init__(self, start=0.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Counter:
    """Records how many times a tool actually ran."""

    def __init__(self):
        self.calls = []
        self.lock = threading.Lock()

    def record(self, *args, **kwargs):
        with self.lock:
            self.calls.append((args, kwargs))
        return {"ok": True, "n": len(self.calls)}


def make_executor(**kwargs):
    clock = FakeClock()
    sleeps = []
    executor = IdempotentToolExecutor(
        clock=clock, sleeper=sleeps.append, **kwargs
    )
    return executor, clock, sleeps


class RegistrationTests(unittest.TestCase):
    def test_unknown_tool(self):
        executor, _, _ = make_executor()
        with self.assertRaises(UnknownToolError):
            executor.call("nope", "k1")

    def test_empty_key_rejected(self):
        executor, _, _ = make_executor()
        executor.register("t", lambda: 1)
        with self.assertRaises(ValueError):
            executor.call("t", "")

    def test_bad_registration(self):
        executor, _, _ = make_executor()
        with self.assertRaises(ValueError):
            executor.register("", lambda: 1)
        with self.assertRaises(TypeError):
            executor.register("t", "not callable")
        with self.assertRaises(ValueError):
            executor.register("t", lambda: 1, retries=-1)
        with self.assertRaises(ValueError):
            executor.register("t", lambda: 1, backoff_s=-0.5)

    def test_bad_ttl(self):
        with self.assertRaises(ValueError):
            IdempotentToolExecutor(ttl_s=0)

    def test_tools_listed(self):
        executor, _, _ = make_executor()
        executor.register("b", lambda: 1)
        executor.register("a", lambda: 1)
        self.assertEqual(executor.tools(), ["a", "b"])


class IdempotencyTests(unittest.TestCase):
    def test_second_call_is_cached(self):
        executor, _, _ = make_executor()
        counter = Counter()
        executor.register("charge", counter.record)

        first = executor.call("charge", "order-1", amount=499)
        second = executor.call("charge", "order-1", amount=499)

        self.assertEqual(len(counter.calls), 1)
        self.assertFalse(first.from_cache)
        self.assertTrue(second.from_cache)
        self.assertEqual(first.value, second.value)
        self.assertEqual(executor.stats.executions, 1)
        self.assertEqual(executor.stats.cache_hits, 1)

    def test_different_keys_execute_separately(self):
        executor, _, _ = make_executor()
        counter = Counter()
        executor.register("charge", counter.record)
        executor.call("charge", "order-1", amount=1)
        executor.call("charge", "order-2", amount=1)
        self.assertEqual(len(counter.calls), 2)

    def test_different_tools_same_key_are_separate(self):
        executor, _, _ = make_executor()
        counter = Counter()
        executor.register("a", counter.record)
        executor.register("b", counter.record)
        executor.call("a", "k", 1)
        executor.call("b", "k", 1)
        self.assertEqual(len(counter.calls), 2)

    def test_key_reuse_with_new_args_rejected(self):
        executor, _, _ = make_executor()
        counter = Counter()
        executor.register("charge", counter.record)
        executor.call("charge", "order-1", amount=499)
        with self.assertRaises(KeyReuseError):
            executor.call("charge", "order-1", amount=999)
        self.assertEqual(len(counter.calls), 1)

    def test_kwarg_order_does_not_matter(self):
        executor, _, _ = make_executor()
        counter = Counter()
        executor.register("charge", counter.record)
        executor.call("charge", "k", amount=5, currency="INR")
        result = executor.call("charge", "k", currency="INR", amount=5)
        self.assertTrue(result.from_cache)
        self.assertEqual(len(counter.calls), 1)

    def test_result_fields(self):
        executor, clock, _ = make_executor()
        executor.register("t", lambda x: x * 2)
        result = executor.call("t", "k", 21)
        self.assertEqual(result.value, 42)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(result.executed_at, clock.now)
        data = result.to_dict()
        self.assertEqual(data["tool"], "t")
        self.assertEqual(data["key"], "k")
        self.assertFalse(data["from_cache"])


class TtlTests(unittest.TestCase):
    def test_cached_inside_ttl(self):
        executor, clock, _ = make_executor(ttl_s=10.0)
        counter = Counter()
        executor.register("t", counter.record)
        executor.call("t", "k")
        clock.advance(9.0)
        result = executor.call("t", "k")
        self.assertTrue(result.from_cache)
        self.assertEqual(len(counter.calls), 1)

    def test_expired_entry_reruns(self):
        executor, clock, _ = make_executor(ttl_s=10.0)
        counter = Counter()
        executor.register("t", counter.record)
        executor.call("t", "k")
        clock.advance(10.0)
        result = executor.call("t", "k")
        self.assertFalse(result.from_cache)
        self.assertEqual(len(counter.calls), 2)

    def test_purge_expired(self):
        executor, clock, _ = make_executor(ttl_s=5.0)
        executor.register("t", lambda: 1)
        executor.call("t", "a")
        executor.call("t", "b")
        clock.advance(6.0)
        self.assertEqual(executor.purge_expired(), 2)
        self.assertEqual(executor.purge_expired(), 0)

    def test_forget(self):
        executor, _, _ = make_executor()
        executor.register("t", lambda: 1)
        executor.call("t", "a")
        self.assertTrue(executor.forget("t", "a"))
        self.assertFalse(executor.forget("t", "a"))

    def test_clear(self):
        executor, _, _ = make_executor()
        executor.register("t", lambda: 1)
        executor.call("t", "a")
        executor.clear()
        self.assertEqual(executor.stats.cache_hits, 0)
        self.assertEqual(executor.in_flight(), 0)


class RetryTests(unittest.TestCase):
    def test_retries_then_succeeds(self):
        executor, _, sleeps = make_executor()
        state = {"n": 0}

        def flaky():
            state["n"] += 1
            if state["n"] < 3:
                raise RuntimeError("boom")
            return "done"

        executor.register("t", flaky, retries=2, backoff_s=0.5)
        result = executor.call("t", "k")
        self.assertEqual(result.value, "done")
        self.assertEqual(result.attempts, 3)
        self.assertEqual(state["n"], 3)
        self.assertEqual(executor.stats.retries, 2)
        # exponential backoff: 0.5 then 1.0
        self.assertEqual(sleeps, [0.5, 1.0])

    def test_exhausted_retries_raise_wrapped_error(self):
        executor, _, _ = make_executor()
        executor.register("t", lambda: (_ for _ in ()).throw(RuntimeError("nope")), retries=1)
        with self.assertRaises(ToolFailedError) as ctx:
            executor.call("t", "k")
        self.assertEqual(ctx.exception.attempts, 2)
        self.assertIsInstance(ctx.exception.last_error, RuntimeError)
        self.assertEqual(executor.stats.failures, 1)

    def test_failure_is_not_cached_by_default(self):
        executor, _, _ = make_executor()
        state = {"n": 0}

        def once_bad():
            state["n"] += 1
            if state["n"] == 1:
                raise RuntimeError("first time fails")
            return "ok"

        executor.register("t", once_bad)
        with self.assertRaises(ToolFailedError):
            executor.call("t", "k")
        result = executor.call("t", "k")
        self.assertEqual(result.value, "ok")
        self.assertEqual(state["n"], 2)

    def test_cache_errors_keeps_failure(self):
        executor, _, _ = make_executor()
        state = {"n": 0}

        def always_bad():
            state["n"] += 1
            raise RuntimeError("down")

        executor.register("t", always_bad, cache_errors=True)
        with self.assertRaises(ToolFailedError):
            executor.call("t", "k")
        with self.assertRaises(ToolFailedError):
            executor.call("t", "k")
        self.assertEqual(state["n"], 1)
        self.assertEqual(executor.stats.cache_hits, 1)


class ConcurrencyTests(unittest.TestCase):
    def test_duplicate_concurrent_calls_run_tool_once(self):
        executor = IdempotentToolExecutor(ttl_s=60.0)
        state = {"n": 0}
        lock = threading.Lock()

        def slow_tool(amount):
            with lock:
                state["n"] += 1
            threading.Event().wait(0.05)
            return {"charged": amount}

        executor.register("charge", slow_tool)

        results = []
        results_lock = threading.Lock()
        barrier = threading.Barrier(6)

        def worker():
            barrier.wait()
            result = executor.call("charge", "order-9", 100)
            with results_lock:
                results.append(result)

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(state["n"], 1)
        self.assertEqual(len(results), 6)
        self.assertEqual({r.value["charged"] for r in results}, {100})
        self.assertEqual(executor.stats.executions, 1)
        self.assertGreaterEqual(executor.stats.single_flight_waits, 1)
        self.assertEqual(executor.in_flight(), 0)

    def test_distinct_keys_run_concurrently(self):
        executor = IdempotentToolExecutor(ttl_s=60.0)
        state = {"n": 0}
        lock = threading.Lock()

        def tool(key_arg):
            with lock:
                state["n"] += 1
            return key_arg

        executor.register("t", tool)
        threads = [
            threading.Thread(target=executor.call, args=("t", f"k{i}", i))
            for i in range(5)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(state["n"], 5)


class FingerprintTests(unittest.TestCase):
    def test_stable_and_sensitive(self):
        self.assertEqual(fingerprint((1, "a"), {"b": 2}), fingerprint((1, "a"), {"b": 2}))
        self.assertNotEqual(fingerprint((1,), {}), fingerprint((2,), {}))
        self.assertNotEqual(fingerprint((), {"a": 1}), fingerprint((), {"a": 2}))


if __name__ == "__main__":
    unittest.main()

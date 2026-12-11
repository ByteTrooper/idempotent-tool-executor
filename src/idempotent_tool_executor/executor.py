"""Run each tool call at most once per idempotency key.

The problem this solves: an agent retries a tool call (timeout, dropped
response, duplicated webhook) and the side effect happens twice - two orders,
two emails, two tickets. Here a caller supplies a key; the executor runs the
tool once, caches the result for a TTL, and makes concurrent duplicates wait
for the in-flight call instead of starting a second one.
"""

from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Tuple

from .errors import KeyReuseError, ToolFailedError, UnknownToolError

EntryKey = Tuple[str, str]


@dataclass
class ToolResult:
    """What a call returned, and how it was served."""

    tool: str
    key: str
    value: Any
    from_cache: bool
    attempts: int
    executed_at: float

    def to_dict(self) -> dict:
        return {
            "tool": self.tool,
            "key": self.key,
            "from_cache": self.from_cache,
            "attempts": self.attempts,
            "executed_at": self.executed_at,
        }


@dataclass
class ExecutorStats:
    """Counters for one executor."""

    executions: int = 0
    cache_hits: int = 0
    single_flight_waits: int = 0
    failures: int = 0
    retries: int = 0

    def to_dict(self) -> dict:
        return {
            "executions": self.executions,
            "cache_hits": self.cache_hits,
            "single_flight_waits": self.single_flight_waits,
            "failures": self.failures,
            "retries": self.retries,
        }


@dataclass
class ToolSpec:
    """A registered tool and its retry policy."""

    name: str
    fn: Callable[..., Any]
    retries: int = 0
    backoff_s: float = 0.0
    cache_errors: bool = False


@dataclass
class _Entry:
    """One in-flight or completed call, keyed by (tool, idempotency key)."""

    fingerprint: str
    event: threading.Event = field(default_factory=threading.Event)
    done: bool = False
    value: Any = None
    error: Optional[BaseException] = None
    executed_at: float = 0.0
    attempts: int = 0


def fingerprint(args: tuple, kwargs: dict) -> str:
    """Stable digest of call arguments, so key reuse with new args is caught."""
    parts = [repr(a) for a in args]
    parts += [f"{name}={value!r}" for name, value in sorted(kwargs.items())]
    digest = hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()
    return digest[:32]


class IdempotentToolExecutor:
    """Thread-safe at-most-once execution per (tool, key).

    clock and sleeper are injectable so tests can control TTL expiry and
    retry backoff without waiting.
    """

    def __init__(
        self,
        ttl_s: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if ttl_s <= 0:
            raise ValueError("ttl_s must be positive")
        self.ttl_s = float(ttl_s)
        self._clock = clock
        self._sleeper = sleeper
        self._lock = threading.Lock()
        self._tools: Dict[str, ToolSpec] = {}
        self._entries: Dict[EntryKey, _Entry] = {}
        self.stats = ExecutorStats()

    # ------------------------------------------------------------ registry

    def register(
        self,
        name: str,
        fn: Callable[..., Any],
        retries: int = 0,
        backoff_s: float = 0.0,
        cache_errors: bool = False,
    ) -> None:
        """Register a tool. Re-registering the same name replaces it."""
        if not name:
            raise ValueError("tool name must not be empty")
        if not callable(fn):
            raise TypeError("fn must be callable")
        if retries < 0:
            raise ValueError("retries must be >= 0")
        if backoff_s < 0:
            raise ValueError("backoff_s must be >= 0")
        with self._lock:
            self._tools[name] = ToolSpec(
                name=name,
                fn=fn,
                retries=int(retries),
                backoff_s=float(backoff_s),
                cache_errors=bool(cache_errors),
            )

    def tools(self) -> list:
        with self._lock:
            return sorted(self._tools)

    # ----------------------------------------------------------------- call

    def call(self, name: str, key: str, *args: Any, **kwargs: Any) -> ToolResult:
        """Execute `name` once for `key`, returning the cached result after that."""
        if not key:
            raise ValueError("idempotency key must not be empty")

        with self._lock:
            spec = self._tools.get(name)
            if spec is None:
                raise UnknownToolError(f"unknown tool {name!r}")

            entry_key: EntryKey = (name, key)
            fp = fingerprint(args, kwargs)
            entry = self._entries.get(entry_key)
            if entry is not None:
                if entry.done and self._is_expired(entry):
                    entry = None
                elif entry.fingerprint != fp:
                    raise KeyReuseError(
                        f"key {key!r} for tool {name!r} was first used with "
                        "different arguments"
                    )

            owner = entry is None
            cached = False
            if entry is None:
                entry = _Entry(fingerprint=fp)
                self._entries[entry_key] = entry
            elif entry.done:
                cached = True
                self.stats.cache_hits += 1
            else:
                self.stats.single_flight_waits += 1

        if owner:
            return self._execute(spec, entry_key, entry, key, args, kwargs)

        if cached:
            return self._cached_result(spec, entry, key)

        # another thread is running this call: wait for it
        entry.event.wait()
        if entry.error is not None:
            raise entry.error
        return ToolResult(
            tool=spec.name,
            key=key,
            value=entry.value,
            from_cache=False,
            attempts=entry.attempts,
            executed_at=entry.executed_at,
        )

    def _execute(
        self,
        spec: ToolSpec,
        entry_key: EntryKey,
        entry: _Entry,
        key: str,
        args: tuple,
        kwargs: dict,
    ) -> ToolResult:
        attempts = 0
        last_error: Optional[BaseException] = None

        while attempts <= spec.retries:
            attempts += 1
            try:
                value = spec.fn(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 - retried, then wrapped
                last_error = exc
                if attempts <= spec.retries:
                    with self._lock:
                        self.stats.retries += 1
                    if spec.backoff_s > 0:
                        self._sleeper(spec.backoff_s * (2 ** (attempts - 1)))
                    continue
                break
            else:
                executed_at = self._clock()
                with self._lock:
                    self.stats.executions += 1
                    entry.value = value
                    entry.attempts = attempts
                    entry.executed_at = executed_at
                    entry.done = True
                entry.event.set()
                return ToolResult(
                    tool=spec.name,
                    key=key,
                    value=value,
                    from_cache=False,
                    attempts=attempts,
                    executed_at=executed_at,
                )

        assert last_error is not None
        error = ToolFailedError(spec.name, attempts, last_error)
        with self._lock:
            self.stats.failures += 1
            if spec.cache_errors:
                entry.error = error
                entry.attempts = attempts
                entry.executed_at = self._clock()
                entry.done = True
            else:
                # not cached: a later call with this key may try again
                if self._entries.get(entry_key) is entry:
                    del self._entries[entry_key]
        entry.event.set()
        raise error

    def _cached_result(self, spec: ToolSpec, entry: _Entry, key: str) -> ToolResult:
        if entry.error is not None:
            raise entry.error
        return ToolResult(
            tool=spec.name,
            key=key,
            value=entry.value,
            from_cache=True,
            attempts=entry.attempts,
            executed_at=entry.executed_at,
        )

    def _is_expired(self, entry: _Entry) -> bool:
        return (self._clock() - entry.executed_at) >= self.ttl_s

    # ----------------------------------------------------------- housekeeping

    def forget(self, name: str, key: str) -> bool:
        """Drop one cached result. Returns True if something was removed."""
        with self._lock:
            return self._entries.pop((name, key), None) is not None

    def purge_expired(self) -> int:
        """Drop every expired completed entry. Returns how many were removed."""
        with self._lock:
            stale = [
                entry_key
                for entry_key, entry in self._entries.items()
                if entry.done and self._is_expired(entry)
            ]
            for entry_key in stale:
                del self._entries[entry_key]
            return len(stale)

    def in_flight(self) -> int:
        with self._lock:
            return sum(1 for entry in self._entries.values() if not entry.done)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

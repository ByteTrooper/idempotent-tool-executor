# idempotent-tool-executor

At-most-once tool execution for agent pipelines. Give each call an
idempotency key; the executor runs the tool once, caches the result for a
TTL, and makes concurrent duplicates wait for the in-flight call instead of
starting a second one.

The failure it prevents: an agent retries a tool after a timeout or a dropped
response and the side effect happens twice. Two orders, two emails, two
support tickets, two charges.

Pure Python standard library. No dependencies.

## How it works

```
call(tool, key, *args)  ->  cached?  ->  return cached result
                        ->  in flight? ->  wait for it, return its result
                        ->  otherwise  ->  execute (with retries), cache, return
```

- **Key** identifies one logical operation, for example `order-1042`. Calling
  again with the same key returns the stored result.
- **Arguments are fingerprinted.** Reusing a key with different arguments
  raises `KeyReuseError` rather than returning a result that belongs to a
  different call.
- **Concurrent duplicates are single-flighted.** The second thread waits on the
  first rather than running the tool twice.
- **Failures are not cached by default**, so a later retry with the same key is
  allowed. Set `cache_errors=True` when a failure is final.
- **TTL** bounds the cache: after `ttl_s` a completed call re-executes.

## Quickstart

```python
from idempotent_tool_executor import IdempotentToolExecutor

executor = IdempotentToolExecutor(ttl_s=300)
executor.register("charge_card", charge_card, retries=2, backoff_s=0.5)

result = executor.call("charge_card", "order-1042", amount=499, currency="INR")
print(result.value, result.from_cache, result.attempts)
```

Eight threads calling that same line at once produce one charge and eight
identical responses:

```
calls: 8 (all with key 'order-1042')
tool executions: 1
responses: 8
distinct charged amounts: 1
elapsed: 51 ms
stats: executions=1 cache_hits=0 single_flight_waits=7
```

## CLI

```bash
python -m idempotent_tool_executor duplicates --calls 8 --delay-ms 50
python -m idempotent_tool_executor flaky --retries 2 --fail-times 2
python -m idempotent_tool_executor duplicates --calls 8 --json
```

`duplicates` fires simultaneous calls with one key and shows the tool ran
once. `flaky` runs a tool that fails twice, then succeeds, showing the retry
count and backoff.

## API

- `IdempotentToolExecutor(ttl_s=300.0, clock=time.monotonic, sleeper=time.sleep)`
- `register(name, fn, retries=0, backoff_s=0.0, cache_errors=False)`
- `call(name, key, *args, **kwargs) -> ToolResult`
- `forget(name, key)`, `purge_expired()`, `in_flight()`, `clear()`, `tools()`
- `stats` — executions, cache hits, single-flight waits, failures, retries
- Errors: `UnknownToolError`, `KeyReuseError`, `ToolFailedError`
  (with `.attempts` and `.last_error`)

Retries use exponential backoff: `backoff_s`, then `2 * backoff_s`, and so on.
`clock` and `sleeper` are injectable, so tests can control TTL expiry and
backoff without waiting.

## Limits, honestly

- **The cache is in-process.** A restart forgets every key, and two processes
  do not share it. For real at-most-once across a fleet you need a shared
  store (Redis, Postgres) with a uniqueness constraint, and the tool's own API
  must also honor an idempotency key. This library is the single-process
  building block, not a distributed guarantee.
- **At-most-once, not exactly-once.** If the process dies after the tool ran
  but before the result was stored, a retry will run it again. Closing that
  window needs a durable store and a two-phase record.
- **The cache holds results in memory** until TTL or `purge_expired()`. Large
  values, or many keys, will grow the process.
- **Waiting has no timeout.** A duplicate call blocks until the in-flight call
  finishes; if that call hangs, so does the waiter. Wrap `call` in your own
  timeout if the tool can hang.
- The argument fingerprint is `repr`-based: two objects that repr identically
  look like the same call, and a repr that changes between calls (for example
  an object with a memory address) looks like a different one.
- The demo tools are local functions with a sleep, not real payment or email
  APIs.

## Tests

```bash
pip install pytest
pytest -q
```

The tests are plain `unittest` classes, so `python -m unittest discover -s
tests` works without pytest.

## License

MIT. See [LICENSE](LICENSE).

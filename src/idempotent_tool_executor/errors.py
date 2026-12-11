"""Errors raised by the executor."""

from __future__ import annotations


class ExecutorError(Exception):
    """Base class for every error this package raises."""


class UnknownToolError(ExecutorError):
    """The tool name was never registered."""


class KeyReuseError(ExecutorError):
    """An idempotency key was reused with different arguments.

    Reusing a key with different arguments is a caller bug: the stored result
    belongs to the first call, so returning it would be silently wrong.
    """


class ToolFailedError(ExecutorError):
    """A tool call failed after every attempt.

    Wraps the last underlying exception so callers see one error type.
    """

    def __init__(self, tool: str, attempts: int, last_error: BaseException) -> None:
        super().__init__(
            f"tool {tool!r} failed after {attempts} attempt(s): "
            f"{type(last_error).__name__}: {last_error}"
        )
        self.tool = tool
        self.attempts = attempts
        self.last_error = last_error

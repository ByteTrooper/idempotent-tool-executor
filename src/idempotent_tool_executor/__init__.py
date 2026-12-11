"""At-most-once tool execution per idempotency key."""

from .errors import (
    ExecutorError,
    KeyReuseError,
    ToolFailedError,
    UnknownToolError,
)
from .executor import (
    ExecutorStats,
    IdempotentToolExecutor,
    ToolResult,
    ToolSpec,
    fingerprint,
)

__version__ = "0.1.0"

__all__ = [
    "ExecutorError",
    "ExecutorStats",
    "IdempotentToolExecutor",
    "KeyReuseError",
    "ToolFailedError",
    "ToolResult",
    "ToolSpec",
    "UnknownToolError",
    "fingerprint",
    "__version__",
]

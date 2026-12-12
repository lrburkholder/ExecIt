"""Types delivered to direct-execution stream callbacks."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .execution import Result


@dataclass(frozen=True)
class OutputPart:
    """An ordered, typed output fragment retained in an execution result."""
    kind: Literal["content", "reasoning"]
    text: str


@dataclass(frozen=True)
class StreamEvent:
    kind: str
    text: str


@dataclass(frozen=True)
class TerminalEvent:
    result: Result
    kind: Literal["terminal"] = field(default="terminal", init=False)

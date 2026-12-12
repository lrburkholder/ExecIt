"""Types delivered to direct-execution stream callbacks."""
from dataclasses import dataclass


@dataclass(frozen=True)
class StreamEvent:
    kind: str
    text: str

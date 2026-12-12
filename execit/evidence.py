"""Typed, in-memory usage summaries; no pricing or persistence is implied."""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True)
class CostEvidence:
    amount: Decimal | None = None
    currency: str | None = None
    source: str | None = None
    completeness: str = "unknown"
    included_attempts: tuple[int, ...] = ()


@dataclass(frozen=True)
class RequestedIdentity:
    provider: str
    model: str
    source: str = "requested"


@dataclass(frozen=True)
class IdentityClaim:
    subject: str
    value: str
    source: str
    attempt_ordinal: int
    scope: str
    frame_index: int
    observed_at: datetime | None = None


@dataclass(frozen=True)
class TokenObservation:
    metric: str
    value: int
    unit: str
    source: str
    attempt_ordinal: int
    scope: str
    completeness: str
    frame_index: int
    observed_at: datetime | None = None


@dataclass(frozen=True)
class TokenEvidence:
    value: int | None
    unit: str
    source: str | None
    completeness: str
    included_attempts: tuple[int, ...]


def summarize_tokens(attempts, field):
    included = tuple((attempt.ordinal, getattr(attempt, field)) for attempt in attempts
                     if getattr(attempt, field) is not None)
    if not included:
        return TokenEvidence(None, "tokens", None, "unknown", ())
    complete_coverage = (len(included) == len(attempts)
                         and all(attempt.outcome == "completed" and attempt.stream_state != "interrupted"
                                 for attempt in attempts))
    if not complete_coverage:
        completeness = "partial"
    elif any(len(attempt.usage_observations) > 1 for attempt in attempts):
        completeness = "unknown"
    else:
        completeness = "complete"
    return TokenEvidence(sum(value for _, value in included), "tokens", "provider_reported",
                         completeness, tuple(ordinal for ordinal, _ in included))

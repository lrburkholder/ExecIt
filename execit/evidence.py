"""Typed, in-memory usage summaries; no pricing or persistence is implied."""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from .request import Failure


@dataclass(frozen=True)
class BackendIdentity:
    package: str
    version: str | None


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


@dataclass(frozen=True)
class Attempt:
    ordinal: int
    started_at: datetime
    ended_at: datetime
    outcome: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    failure: Failure | None = None
    stream_state: str = "not_streamed"
    usage_observations: tuple[tuple[int | None, int | None, int | None], ...] = ()
    reported_model: str | None = None
    response_id: str | None = None
    identity_observations: tuple[tuple[str | None, str | None], ...] = ()
    finish_reason: str | None = None
    finish_reason_observations: tuple[str, ...] = ()

    @property
    def input_token_source(self):
        return "provider_reported" if self.input_tokens is not None else None

    @property
    def output_token_source(self):
        return "provider_reported" if self.output_tokens is not None else None

    @property
    def token_observations(self):
        if self.outcome != "completed" or self.stream_state == "interrupted":
            completeness = "partial"
        elif self.stream_state == "not_streamed" and len(self.usage_observations) == 1:
            completeness = "complete"
        else:
            completeness = "unknown"
        names = ("input_tokens", "output_tokens", "total_tokens")
        return tuple(TokenObservation(name, value, "tokens", "provider_reported", self.ordinal,
                                      "attempt", completeness, index)
                     for index, frame in enumerate(self.usage_observations, start=1)
                     for name, value in zip(names, frame) if value is not None)

    @property
    def identity_claims(self):
        return tuple(IdentityClaim(subject, value, "provider_reported", self.ordinal, "attempt", index)
                     for index, frame in enumerate(self.identity_observations, start=1)
                     for subject, value in zip(("model", "response_id"), frame) if value is not None)

    @property
    def cost_evidence(self):
        return CostEvidence()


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
    elif any(attempt.stream_state != "not_streamed" or len(attempt.usage_observations) > 1
             for attempt in attempts):
        completeness = "unknown"
    else:
        completeness = "complete"
    return TokenEvidence(sum(value for _, value in included), "tokens", "provider_reported",
                         completeness, tuple(ordinal for ordinal, _ in included))

"""One-request usage experiments; not an ExecIt adapter."""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from pydantic_ai.models.openai import OpenAIChatModel, OpenAIStreamedResponse
from pydantic_ai.models.openrouter import OpenRouterModel


@dataclass(frozen=True)
class ObservedUsage:
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None


def observed_counters(usage):
    def counter(name):
        value = getattr(usage, name, None) if usage is not None else None
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError('Invalid usage counter')
        return value

    return ObservedUsage(counter('prompt_tokens'), counter('completion_tokens'), counter('total_tokens'))


def incomplete(observed):
    return None in (observed.input_tokens, observed.output_tokens, observed.total_tokens)


class PartialUsageStream(OpenAIStreamedResponse):
    async def validate_chunks(self):
        self.observed_frames = []
        async for chunk in super().validate_chunks():
            if chunk.usage is not None:
                observed = observed_counters(chunk.usage)
                self.observed_frames.append(observed)
                if incomplete(observed):
                    chunk = chunk.model_copy(update={'usage': None})
            yield chunk


class PartialUsageModel(OpenAIChatModel):
    """Capture raw counters before suppressing incomplete usage for validation.

    Instantiate per request: this holds mutable evidence and is not safe to
    share across concurrent calls. The normalized response must not be used as
    the source of token evidence when usage was incomplete.
    """

    observed_usage: ObservedUsage | None = None

    @property
    def streamed_response_cls(self):
        return PartialUsageStream

    def validate_completion(self, response):
        observed = observed_counters(response.usage)
        if incomplete(observed):
            # Tell the upstream mapper usage is unmeasured rather than inventing
            # zeros. The separately captured evidence is authoritative here.
            response = response.model_copy(update={'usage': None})
        validated = super().validate_completion(response)
        self.observed_usage = observed
        return validated


class PartialUsageOpenRouterModel(OpenRouterModel):
    """Capture an OpenRouter reported cost and counters for one non-streamed call."""

    observed_usage: ObservedUsage | None = None
    reported_cost: Decimal | None = None

    def validate_completion(self, response):
        observed = observed_counters(response.usage)
        raw_cost = getattr(response.usage, 'cost', None) if response.usage is not None else None
        if raw_cost is not None:
            if isinstance(raw_cost, bool):
                raise ValueError('Invalid reported cost')
            try:
                raw_cost = Decimal(str(raw_cost))
            except InvalidOperation:
                raise ValueError('Invalid reported cost') from None
            if not raw_cost.is_finite() or raw_cost < 0:
                raise ValueError('Invalid reported cost')
        if incomplete(observed):
            response = response.model_copy(update={'usage': None})
        validated = super().validate_completion(response)
        self.observed_usage = observed
        self.reported_cost = raw_cost
        return validated

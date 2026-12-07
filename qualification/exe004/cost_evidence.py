"""Narrow offline OpenAI price-estimation experiment; not billing evidence."""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

import genai_prices
from pydantic_ai.usage import RequestUsage

from partial_usage import ObservedUsage


@dataclass(frozen=True)
class CostEvidence:
    amount: Decimal | None
    source: Literal['estimated', 'unknown']
    model: str
    priced_at: datetime
    pricing_library_version: str = genai_prices.__version__
    currency: str = 'USD'
    assumptions: tuple[str, ...] = ('text-only token pricing', 'no cached-token discounts',
                                    'standard tier', 'no tool charges')
    applied_rates: str | None = None
    auto_update_timestamp: datetime | None = None


def estimate_openai_cost(usage: ObservedUsage, reported_model: str, priced_at: datetime) -> CostEvidence:
    """Only estimate from complete token totals and a known model price snapshot."""
    if priced_at.tzinfo is None or priced_at.utcoffset() is None:
        raise ValueError('Pricing timestamp must include a timezone')
    unknown = CostEvidence(None, 'unknown', reported_model, priced_at)
    values = (usage.input_tokens, usage.output_tokens, usage.total_tokens)
    if any(value is not None and (type(value) is not int or value < 0) for value in values):
        raise ValueError('Invalid token count')
    if None in values:
        return unknown
    if usage.total_tokens != usage.input_tokens + usage.output_tokens:
        raise ValueError('Inconsistent token totals')
    try:
        result = genai_prices.calc_price(
            RequestUsage(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens),
            reported_model, provider_id='openai', genai_request_timestamp=priced_at,
        )
    except LookupError:
        return unknown
    return CostEvidence(result.total_price, 'estimated', reported_model, priced_at,
                        applied_rates=repr(result.model_price), auto_update_timestamp=result.auto_update_timestamp)

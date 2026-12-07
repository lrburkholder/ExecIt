"""Narrow experimental preflight/retry policy for EXE-004, not a production adapter."""
import asyncio
import os
from dataclasses import dataclass

from openai import AsyncOpenAI
from pydantic_ai import direct
from pydantic_ai.exceptions import ModelConnectionError, ModelHTTPError, ModelInvalidResponseError, ModelQuotaExceededError
from pydantic_ai.messages import ModelRequest
from pydantic_ai.providers.openai import OpenAIProvider
from partial_usage import PartialUsageModel


class ProbeFailure(Exception):
    def __init__(self, message, *, category='configuration'):
        self.category = category
        super().__init__(message)


def http_failure_category(exc):
    if isinstance(exc, ModelQuotaExceededError):
        return 'quota'
    if exc.status_code in (401, 403):
        return 'authentication'
    if exc.status_code == 429:
        return 'rate_limit'
    if 500 <= exc.status_code <= 599:
        return 'server'
    return 'rejected'


@dataclass(frozen=True)
class FailedAttempt:
    status: int | None
    input_tokens: None = None
    output_tokens: None = None
    cost: None = None


async def execute(url, *, credential_env, required_constraints=(), max_attempts=1, failed_attempts=None,
                  successful_usage=None, http_client=None):
    if required_constraints:
        raise ProbeFailure('Unsupported required constraint')
    if max_attempts < 1:
        raise ProbeFailure('Invalid attempt bound')
    credential = os.environ.get(credential_env)
    if not credential:
        raise ProbeFailure('Missing required credential')
    failure_category = 'provider'
    async with AsyncOpenAI(base_url=url, api_key=credential, max_retries=0, http_client=http_client) as client:
        provider = OpenAIProvider(openai_client=client)
        for attempt in range(max_attempts):
            model = PartialUsageModel('requested-model', provider=provider)
            try:
                result = await direct.model_request(model, [ModelRequest.user_text_prompt('probe')])
                if successful_usage is not None:
                    successful_usage.append(model.observed_usage)
                return result
            except ModelHTTPError as exc:
                failure_category = http_failure_category(exc)
                if failed_attempts is not None:
                    failed_attempts.append(FailedAttempt(status=exc.status_code))
                transient = not isinstance(exc, ModelQuotaExceededError) and (
                    exc.status_code == 429 or 500 <= exc.status_code <= 599
                )
                if not transient or attempt + 1 == max_attempts:
                    break
            except (ModelConnectionError, ModelInvalidResponseError, ValueError) as exc:
                failure_category = 'connection' if isinstance(exc, ModelConnectionError) else 'invalid_response'
                if failed_attempts is not None:
                    failed_attempts.append(FailedAttempt(status=None))
                # Delivery can be ambiguous; do not replay in this experiment.
                break
            except asyncio.CancelledError:
                if failed_attempts is not None:
                    failed_attempts.append(FailedAttempt(status=None))
                raise
    # Raise after leaving the exception handler so the provider error is not
    # retained in the public exception's context.
    raise ProbeFailure('Provider request failed', category=failure_category)


async def execute_stream(url, *, credential_env, emit, required_constraints=(), failed_attempts=None, http_client=None):
    if required_constraints:
        raise ProbeFailure('Unsupported required constraint')
    credential = os.environ.get(credential_env)
    if not credential:
        raise ProbeFailure('Missing required credential')
    callback_error = None
    failure_category = 'provider'
    async with AsyncOpenAI(base_url=url, api_key=credential, max_retries=0, http_client=http_client) as client:
        model = PartialUsageModel('requested-model', provider=OpenAIProvider(openai_client=client))
        try:
            async with direct.model_request_stream(model, [ModelRequest.user_text_prompt('probe')]) as stream:
                async for event in stream:
                    try:
                        emit(event)
                    except Exception as exc:
                        callback_error = exc
                        break
                if callback_error is None:
                    return stream.get(), stream.observed_frames
        except asyncio.CancelledError:
            if failed_attempts is not None:
                failed_attempts.append(FailedAttempt(status=None))
            raise
        except ModelHTTPError as exc:
            failure_category = http_failure_category(exc)
            if failed_attempts is not None:
                failed_attempts.append(FailedAttempt(status=exc.status_code))
        except (ModelConnectionError, ModelInvalidResponseError, ValueError) as exc:
            failure_category = 'connection' if isinstance(exc, ModelConnectionError) else 'invalid_response'
            if failed_attempts is not None:
                failed_attempts.append(FailedAttempt(status=None))
        except Exception:
            if failed_attempts is not None:
                failed_attempts.append(FailedAttempt(status=None))
            raise
    if callback_error is not None:
        if failed_attempts is not None:
            failed_attempts.append(FailedAttempt(status=None))
        raise callback_error
    raise ProbeFailure('Provider request failed', category=failure_category)

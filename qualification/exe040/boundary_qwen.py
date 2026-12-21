"""Exercise pinned Qwen admission against a caller-controlled local Ollama."""
import asyncio
import json
from pathlib import Path

import httpx2
from tokenizers import Tokenizer

from execit import (Constraint, ContextLimit, Execution, Generation, Message,
                    ReasoningEffort, Request, Target)
from execit.qwen35 import Qwen35Counter

TOKENIZER = Path('.venv-exe040/qwen/tokenizer.json')
TARGET = Target('ollama', 'exe040-qwen35:9b', 'http://127.0.0.1:11434/v1')


def prompt_for(tokenizer, desired, suffix=' Return only OK.'):
    prefix = 'Synthetic filler word. ' * ((desired - 128) // 4)
    for extra in range(256):
        text = prefix + 'x ' * extra + suffix
        rendered = ('<|im_start|>user\n' + text.strip(' ') + '<|im_end|>\n'
                    '<|im_start|>assistant\n<think>\n\n</think>\n\n')
        if len(tokenizer.encode(rendered, add_special_tokens=False).ids) == desired:
            return text
    raise ValueError('Could not construct requested synthetic token count')


class CountTransport(httpx2.AsyncBaseTransport):
    def __init__(self):
        self.calls = 0
        self.inner = httpx2.AsyncHTTPTransport(retries=0, trust_env=False)

    async def handle_async_request(self, request):
        self.calls += 1
        return await self.inner.handle_async_request(request)

    async def aclose(self):
        await self.inner.aclose()


async def main():
    tokenizer = Tokenizer.from_file(str(TOKENIZER))
    counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
    for reserve, desired in ((2048, 6143), (2048, 6144), (2048, 6145),
                             (4096, 4095), (4096, 4096), (4096, 4097)):
        prompt = prompt_for(tokenizer, desired)
        transport = CountTransport()
        request = Request('exe040-boundary', TARGET, (Message('user', prompt),), None,
                          (Constraint.NO_RETRIES,),
                          Generation(max_output_tokens=reserve, reasoning_effort=ReasoningEffort.NONE),
                          retry_allowance=0, timeout=900, context_limit=ContextLimit(8192, reserve, 0))
        try:
            result = await Execution(request, token_counter=counter.count, _transport=transport).run()
            count = result.preflight_tokens
            data = {'input_target': desired, 'reservation': reserve,
                    'count': count.value if count else None, 'kind': count.kind.value if count else None,
                    'status': result.status, 'failure': result.failure.detail if result.failure else None,
                    'provider_input': result.input_usage.value, 'provider_output': result.output_usage.value,
                    'calls': transport.calls}
            print(json.dumps(data), flush=True)
            expected_fit = desired + reserve <= 8192
            if (count is None or count.value != desired or
                    transport.calls != int(expected_fit) or
                    (expected_fit and (result.status != 'completed' or result.input_usage.value != desired)) or
                    (not expected_fit and (result.failure is None or
                                           result.failure.detail != 'context_limit_exceeded'))):
                raise RuntimeError('Boundary observation did not match')
        finally:
            await transport.aclose()


if __name__ == '__main__':
    asyncio.run(main())

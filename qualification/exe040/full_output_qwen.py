"""Check a full 2,048-token output reservation at the 8,192-token boundary."""
import asyncio
import json

from tokenizers import Tokenizer

from boundary_qwen import CountTransport, TARGET, TOKENIZER, prompt_for
from execit import Constraint, ContextLimit, Execution, Generation, Message, ReasoningEffort, Request
from execit.qwen35 import Qwen35Counter


async def main():
    tokenizer = Tokenizer.from_file(str(TOKENIZER))
    prompt = prompt_for(tokenizer, 6144,
                        ' Write a very long detailed story of at least 10000 words about a space voyage. '
                        'Continue until interrupted and do not summarize or finish early.')
    counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
    transport = CountTransport()
    request = Request('exe040-full-output', TARGET, (Message('user', prompt),), None,
                      (Constraint.NO_RETRIES,),
                      Generation(max_output_tokens=2048, reasoning_effort=ReasoningEffort.NONE),
                      retry_allowance=0, timeout=1800, context_limit=ContextLimit(8192, 2048, 0))
    try:
        result = await Execution(request, token_counter=counter.count, _transport=transport).run()
        print(json.dumps({'count': result.preflight_tokens.value if result.preflight_tokens else None,
                          'status': result.status, 'failure': result.failure.detail if result.failure else None,
                          'provider_input': result.input_usage.value, 'provider_output': result.output_usage.value,
                          'finish_reason': result.finish_reason, 'calls': transport.calls}), flush=True)
        if (result.status != 'completed' or result.input_usage.value != 6144 or
                result.output_usage.value != 2048 or transport.calls != 1):
            raise RuntimeError('Full-output observation did not match')
    finally:
        await transport.aclose()


if __name__ == '__main__':
    asyncio.run(main())

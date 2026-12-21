"""Compare the admitted counter with Ollama for synthetic ASCII messages."""
import asyncio
import json

from boundary_qwen import CountTransport, TARGET, TOKENIZER
from execit import Constraint, ContextLimit, Execution, Generation, Message, ReasoningEffort, Request
from execit.qwen35 import Qwen35Counter


async def main():
    cases = (
        ('spaces', '  Please answer OK.  ', False),
        ('digits', 'Analyze 1234567890 000123 -42 3.14159265. Answer OK.', False),
        ('punctuation', r'''Quotes " ' ;:,.!? ()[]{}/\\@#$%^&*_+=|-~` please answer OK.''', False),
        ('repetition', 'alpha beta gamma ' * 64 + 'Return only OK.', False),
        ('stream', "Don't elaborate; return OK!", True),
    )
    counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
    for name, prompt, stream in cases:
        transport = CountTransport()
        request = Request('exe040-corpus', TARGET, (Message('user', prompt),), None,
                          (Constraint.NO_RETRIES,),
                          Generation(max_output_tokens=16, reasoning_effort=ReasoningEffort.NONE),
                          retry_allowance=0, timeout=600, context_limit=ContextLimit(8192, 16, 0))
        try:
            result = await Execution(request, token_counter=counter.count, stream=stream,
                                     _transport=transport).run()
            count = result.preflight_tokens
            print(json.dumps({'case': name, 'stream': stream, 'status': result.status,
                              'count': count.value if count else None,
                              'provider_input': result.input_usage.value,
                              'calls': transport.calls}), flush=True)
            if (result.status != 'completed' or count is None or count.value != result.input_usage.value
                    or transport.calls != 1):
                raise RuntimeError('Corpus observation did not match')
        finally:
            await transport.aclose()


if __name__ == '__main__':
    asyncio.run(main())

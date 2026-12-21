"""Compare deterministic synthetic Unicode samples without recording text."""
import asyncio
import json
import random

from boundary_qwen import CountTransport, TARGET, TOKENIZER
from execit import Constraint, ContextLimit, Execution, Generation, Message, ReasoningEffort, Request
from execit.qwen35 import Qwen35Counter


async def main():
    generator = random.Random(40040)
    alphabet = ('abcdefghijklmnopqrstuvwxyz ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.,!?\n\t'
                '猫日本語漢字한글한éèàößΩλЖщمرحباשלוםहिन्दीกขค๙'
                'α\u0301\u0327👩🏽\u200d💻🌍🏳️\u200d🌈\u00a0\u2003\u200b\u2060１２٣٤')
    counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
    for index in range(60):
        content = ''.join(generator.choice(alphabet) for _ in range(generator.randint(8, 180))) + ' OK.'
        messages = (Message('user', content),)
        if index % 3 == 0:
            messages = (Message('system', 'Answer concisely.'), Message('user', 'こんにちは'),
                        Message('assistant', '了解。'), Message('user', content))
        request = Request('exe040-fuzz', TARGET, messages, None, (Constraint.NO_RETRIES,),
                          Generation(max_output_tokens=1, reasoning_effort=ReasoningEffort.NONE),
                          retry_allowance=0, timeout=600, context_limit=ContextLimit(8192, 1, 0))
        transport = CountTransport()
        try:
            result = await Execution(request, token_counter=counter.count, _transport=transport).run()
            count = result.preflight_tokens.value if result.preflight_tokens else None
            if (result.status != 'completed' or count != result.input_usage.value or transport.calls != 1):
                print(json.dumps({'case': index, 'status': result.status, 'count': count,
                                  'provider_input': result.input_usage.value, 'calls': transport.calls}), flush=True)
                raise RuntimeError('Synthetic Unicode comparison did not match')
        finally:
            await transport.aclose()
    print(json.dumps({'seed': 40040, 'cases': 60, 'matches': 60}), flush=True)


if __name__ == '__main__':
    asyncio.run(main())

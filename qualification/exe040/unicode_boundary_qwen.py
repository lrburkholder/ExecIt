"""Exercise Unicode multi-turn admission at the local 8,192-token boundary."""
import asyncio
import json
from pathlib import Path

from jinja2 import Environment
from tokenizers import Tokenizer

from boundary_qwen import CountTransport, TARGET, TOKENIZER
from execit import Constraint, ContextLimit, Execution, Generation, Message, ReasoningEffort, Request
from execit.qwen35 import Qwen35Counter


def messages_for(tokenizer, template, desired, suffix=' Return only OK.'):
    history = [{'role': 'system', 'content': '请简洁回答。'},
               {'role': 'user', 'content': '你好 🌍 cafe\u0301'},
               {'role': 'assistant', 'content': '你好，我已收到。'}]

    def build(repetitions, extra):
        last = 'Synthetic filler word. ' * repetitions + 'x ' * extra + suffix
        return history + [{'role': 'user', 'content': last}]

    def size(messages):
        text = template.render(messages=messages, add_generation_prompt=True, enable_thinking=False,
                               tools=None, add_vision_id=False)
        return len(tokenizer.encode(text, add_special_tokens=False).ids)

    low, high = 0, desired
    while low < high:
        middle = (low + high + 1) // 2
        if size(build(middle, 0)) <= desired:
            low = middle
        else:
            high = middle - 1
    for extra in range(64):
        messages = build(low, extra)
        if size(messages) == desired:
            return tuple(Message(item['role'], item['content']) for item in messages)
    raise ValueError('Could not construct requested synthetic token count')


async def main():
    tokenizer = Tokenizer.from_file(str(TOKENIZER))
    tokenizer.normalizer = None
    template = Environment().from_string(Path('.venv-exe040/qwen/chat_template.jinja').read_text(encoding='utf-8'))
    counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
    for reserve, desired in ((2048, 6143), (2048, 6144), (2048, 6145),
                             (4096, 4095), (4096, 4096), (4096, 4097)):
        messages = messages_for(tokenizer, template, desired)
        transport = CountTransport()
        request = Request('exe040-unicode-boundary', TARGET, messages, None, (Constraint.NO_RETRIES,),
                          Generation(max_output_tokens=reserve, reasoning_effort=ReasoningEffort.NONE),
                          retry_allowance=0, timeout=900, context_limit=ContextLimit(8192, reserve, 0))
        try:
            result = await Execution(request, token_counter=counter.count, _transport=transport).run()
            count = result.preflight_tokens
            print(json.dumps({'input_target': desired, 'reservation': reserve,
                              'count': count.value if count else None,
                              'status': result.status, 'failure': result.failure.detail if result.failure else None,
                              'provider_input': result.input_usage.value,
                              'provider_output': result.output_usage.value, 'calls': transport.calls}), flush=True)
            fits = desired + reserve <= 8192
            if (count is None or count.value != desired or transport.calls != int(fits) or
                    (fits and (result.status != 'completed' or result.input_usage.value != desired)) or
                    (not fits and (result.failure is None or result.failure.detail != 'context_limit_exceeded'))):
                raise RuntimeError('Unicode boundary observation did not match')
        finally:
            await transport.aclose()


if __name__ == '__main__':
    asyncio.run(main())

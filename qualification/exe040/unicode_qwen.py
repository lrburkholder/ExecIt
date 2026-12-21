"""Compare Unicode/multi-turn admission counts against a local Qwen runtime."""
import asyncio
import json

from boundary_qwen import CountTransport, TARGET, TOKENIZER
from execit import Constraint, ContextLimit, Execution, Generation, Message, ReasoningEffort, Request
from execit.qwen35 import Qwen35Counter


async def main():
    cases = (
        ('cjk', (Message('user', '你好世界，请回答 OK。'),), False),
        ('decomposed', (Message('user', 'Compare cafe\u0301 and café. Say OK.'),), False),
        ('emoji', (Message('user', '👩🏽\u200d💻 🌍 🏳️\u200d🌈 reply OK.'),), True),
        ('rtl', (Message('user', 'مرحبا بالعالم שלום לעולם Say OK.'),), False),
        ('hangul-jamo', (Message('user', '한글 한글 말해요.'),), False),
        ('combining-marks', (Message('user', 'a\u0300\u0327 o\u0308\u0301 n\u0303 OK.'),), False),
        ('nonlatin-digits', (Message('user', '١٢٣۴۵۶ १२३ １２３ OK.'),), False),
        ('format-characters', (Message('user', 'A\u200bB\u200cC\u2060D\ufeffE OK.'),), False),
        ('astral-symbols', (Message('user', '𝕬𝔅𝒞 𐐷 𓀀 𝟙𝟚𝟛 OK.'),), False),
        ('casefold', (Message('user', "a'ſ a'S a'ı a'İ a'K a'ﬅ OK."),), False),
        ('indic-marks', (Message('user', 'नमस्ते क्‍ष हिन्दी বাংলা অসমীয়া தமிழ் OK.'),), False),
        ('combining-order', (Message('user', 'a\u034f\u0301\u0315\u0327 b\u20dd\u0308 OK.'),), False),
        ('compatibility', (Message('user', 'ﬃ ﬁ ① ㍑ Å Å A\u030a OK.'),), False),
        ('non-breaking-space', (Message('user', 'A\u00a0B\u202fC\u2007D\u0085E OK.'),), False),
        ('whitespace', (Message('user', '\u3000\u2003Hello\nworld\tOK.\u00a0'),), False),
        ('system', (Message('system', '请简短回答。'), Message('user', '猫 🌍: say OK.')), False),
        ('multiturn', (Message('system', 'Respond briefly.'), Message('user', '你好，世界。'),
                       Message('assistant', '你好！'), Message('user', 'e\u0301: say OK.')), False),
        ('multiturn-stream', (Message('user', 'مرحبا'), Message('assistant', 'أهلا'),
                              Message('user', '日本語で短く答えて。')), True),
    )
    counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
    for name, messages, stream in cases:
        transport = CountTransport()
        request = Request('exe040-unicode', TARGET, messages, None, (Constraint.NO_RETRIES,),
                          Generation(max_output_tokens=32, reasoning_effort=ReasoningEffort.NONE),
                          retry_allowance=0, timeout=600, context_limit=ContextLimit(8192, 32, 0))
        try:
            result = await Execution(request, token_counter=counter.count, stream=stream,
                                     _transport=transport).run()
            count = result.preflight_tokens
            observation = {'case': name, 'stream': stream, 'status': result.status,
                           'count': count.value if count else None, 'kind': count.kind.value if count else None,
                           'provider_input': result.input_usage.value, 'calls': transport.calls,
                           'failure': result.failure.detail if result.failure else None}
            print(json.dumps(observation), flush=True)
            if (result.status != 'completed' or count is None or count.value != result.input_usage.value
                    or transport.calls != 1):
                raise RuntimeError('Unicode observation did not match')
        finally:
            await transport.aclose()


if __name__ == '__main__':
    asyncio.run(main())

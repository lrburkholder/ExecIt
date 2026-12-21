"""Compare synthetic Qwen template counts with local Ollama usage.

Requires the pinned files and dependencies documented in the assessment.
The output contains counts and artifact identities, never request text.
"""
import asyncio
import hashlib
import json
from pathlib import Path
from urllib.request import urlopen

from jinja2 import Environment
from tokenizers import Tokenizer

from execit import CountKind, Execution, Generation, Message, Request, Target, TokenCount

ROOT = Path('.venv-exe040/qwen')
MODEL = 'qwen3.5:9b'
ENDPOINT = 'http://127.0.0.1:11434/v1'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fail(message):
    raise ValueError(message)


async def main():
    tokenizer_file = ROOT / 'tokenizer.json'
    template_file = ROOT / 'chat_template.jinja'
    tokenizer = Tokenizer.from_file(str(tokenizer_file))
    template = Environment(extensions=['jinja2.ext.loopcontrols']).from_string(template_file.read_text(encoding='utf-8'))
    tags = json.load(urlopen('http://127.0.0.1:11434/api/tags', timeout=10))
    model = next(item for item in tags['models'] if item['name'] == MODEL)
    server_version = json.load(urlopen('http://127.0.0.1:11434/api/version', timeout=10))['version']
    identity = {'model': MODEL, 'model_digest': model['digest'], 'ollama_version': server_version,
                'tokenizer_revision': 'cc5442c03a5c0bff0bd4c6888d9a40029c637733',
                'tokenizer_sha256': sha(tokenizer_file), 'template_sha256': sha(template_file),
                'tokenizers_version': '0.22.2', 'jinja2_version': '3.1.6'}
    provenance = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()

    async def counter(target, body):
        payload = json.loads(body)
        if target.model != MODEL or payload.get('reasoning_effort') != 'none':
            return TokenCount(CountKind.UNAVAILABLE, None)
        rendered = template.render(messages=payload['messages'], add_generation_prompt=True,
                                   enable_thinking=False, tools=None, add_vision_id=False,
                                   raise_exception=fail)
        return TokenCount(CountKind.ESTIMATED, len(tokenizer.encode(rendered, add_special_tokens=False).ids),
                          provenance)

    scenarios = (
        ('short', (Message('user', 'Reply with OK.'),)),
        ('unicode', (Message('system', 'Respond briefly.'), Message('user', '猫 🌍: say OK.'))),
        ('long', (Message('user', 'Synthetic filler word. ' * 500 + ' Return only OK.'),)),
    )
    print(json.dumps({'identity': identity, 'provenance': provenance}), flush=True)
    for name, messages in scenarios:
        request = Request('exe040-' + name, Target('ollama', MODEL, ENDPOINT), messages, None, (),
                          Generation(max_output_tokens=16), retry_allowance=0, timeout=600)
        report = await Execution(request, token_counter=counter).run()
        count = report.preflight_tokens
        print(json.dumps({'scenario': name, 'status': report.status,
                          'failure': report.failure.detail if report.failure else None,
                          'local_count': count.value if count else None,
                          'count_kind': count.kind.value if count else None,
                          'provider_input': report.input_usage.value,
                          'provider_completeness': report.input_usage.completeness,
                          'provider_output': report.output_usage.value}), flush=True)


if __name__ == '__main__':
    asyncio.run(main())

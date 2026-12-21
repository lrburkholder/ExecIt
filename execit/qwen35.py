"""Narrow, caller-controlled local Ollama Qwen 3.5 9B counter.

The caller must keep the local server and model configuration under exclusive
control throughout execution. See the EXE-040 qualification document.
"""
import asyncio
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import platform
import sys
from threading import Lock

from . import _routes
from .request import CountKind, Target, TokenCount, count_binding

_TOKENIZER_SHA = '5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42'
_MODEL_SHA = '5852b52876b93f88a1d3b8f6a9888e3f6f904a38dff024a18f28831f6cbc1048'
_TEMPLATE_SHA = 'b507b9c2f6ca642bffcd06665ea7c91f235fd32daeefdf875a0f938db05fb315'
_MODEL = 'exe040-qwen35:9b'
_CONTEXT = 8192
_GO_WHITESPACE = ('\t\n\v\f\r \u0085\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005'
                  '\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000')
_VERSIONS = {'tokenizers': '0.22.2', 'pydantic-ai-slim': '2.79.0', 'openai': '3.65.0',
             'httpx2': '2.18.0', 'httpcore2': '2.18.0'}
_QUALIFICATION = {'counter': 'exe040-qwen35-unicode-multiturn-v2', 'model': _MODEL,
                  'model_digest': _MODEL_SHA, 'tokenizer_digest': _TOKENIZER_SHA,
                  'template_digest': _TEMPLATE_SHA, 'renderer': 'qwen3.5', 'parser': 'qwen3.5',
                  'normalizer': 'none', 'context_limit': _CONTEXT, 'ollama': '0.40.24',
                  'python': 'cpython-3.14.6', 'platform': 'windows-x64', 'dependencies': _VERSIONS}
_PROVENANCE = hashlib.sha256(json.dumps(_QUALIFICATION, sort_keys=True,
                                       separators=(',', ':')).encode('ascii')).hexdigest()


async def _thread_work(function, *args, **kwargs):
    """Keep cancelled workers visible to the execution cleanup budget."""
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if task.done() and not task.cancelled():
            try:
                task.result()
            except Exception:
                pass
        raise


def _render_conversation(messages):
    """Render the supported, no-tools subset of the pinned Ollama renderer."""
    if type(messages) is not list or not 1 <= len(messages) <= 64:
        raise ValueError('Unsupported messages')
    rendered_parts = []
    total_bytes = 0
    expected_role = 'user'
    for index, message in enumerate(messages):
        if type(message) is not dict or set(message) != {'role', 'content'}:
            raise ValueError('Unsupported message')
        role, content = message['role'], message['content']
        if index == 0 and role == 'system':
            pass
        elif role == expected_role:
            expected_role = 'assistant' if role == 'user' else 'user'
        else:
            raise ValueError('Unsupported conversation order')
        if (type(content) is not str or any(
                char in '<>' or (ord(char) < 32 and char not in '\t\n\r')
                or (127 <= ord(char) <= 159 and ord(char) != 133) for char in content)):
            raise ValueError('Unsupported content')
        total_bytes += len(content.encode('utf-8'))
        trimmed = content.strip(_GO_WHITESPACE)
        if not trimmed or total_bytes > 65536:
            raise ValueError('Unsupported content')
        rendered_parts.append('<|im_start|>' + role + '\n' + trimmed + '<|im_end|>\n')
    if messages[-1]['role'] != 'user':
        raise ValueError('Conversation must end with a user message')
    return ''.join(rendered_parts) + '<|im_start|>assistant\n<think>\n\n</think>\n\n'


class Qwen35Counter:
    """Count qualified Unicode text conversations on a controlled local server."""

    def __init__(self, tokenizer_path, *, trust_local_runtime, _identity_transport=None):
        if trust_local_runtime is not True:
            raise ValueError('Explicit local runtime trust is required')
        self._tokenizer_path = Path(tokenizer_path)
        self._identity_transport = _identity_transport
        self._tokenizer = None
        self._tokenizer_lock = Lock()

    def _load_tokenizer(self):
        if (sys.implementation.name != 'cpython' or sys.version_info[:3] != (3, 14, 6)
                or platform.system() != 'Windows' or platform.machine().lower() not in ('amd64', 'x86_64')
                or any(version(name) != expected for name, expected in _VERSIONS.items())):
            raise ValueError('Unsupported dependency version')
        data = self._tokenizer_path.read_bytes()
        if hashlib.sha256(data).hexdigest() != _TOKENIZER_SHA:
            raise ValueError('Tokenizer identity mismatch')
        with self._tokenizer_lock:
            if self._tokenizer is None:
                from tokenizers import Tokenizer
                tokenizer = Tokenizer.from_str(data.decode('utf-8'))
                # Ollama's pinned GGUF tokenizer preserves input bytes; the HF
                # artifact's NFC normalizer otherwise undercounts decomposed text.
                tokenizer.normalizer = None
                self._tokenizer = tokenizer
            return self._tokenizer

    async def _verify_runtime(self, target):
        import httpx2
        base = target.endpoint[:-3]
        async with httpx2.AsyncClient(transport=self._identity_transport, trust_env=False,
                                      follow_redirects=False, timeout=5) as client:
            versions = await client.get(base + '/api/version')
            tags = await client.get(base + '/api/tags')
            show = await client.post(base + '/api/show', json={'model': target.model})
            for response in (versions, tags, show):
                response.raise_for_status()
            info, models = show.json(), tags.json()['models']
            matching = [item for item in models if item.get('name') == target.model]
            return (versions.json().get('version') == '0.40.24' and len(matching) == 1
                    and matching[0].get('digest') == _MODEL_SHA
                    and info.get('renderer') == 'qwen3.5' and info.get('parser') == 'qwen3.5'
                    and info.get('template_source') == 'renderer_parser'
                    and info.get('serving_context_length') == _CONTEXT
                    and hashlib.sha256(info.get('template', '').encode()).hexdigest() == _TEMPLATE_SHA)

    async def count(self, target, body):
        """Return an exact count or unavailable without including request text."""
        try:
            if (type(target) is not Target or target.provider != 'ollama' or target.model != _MODEL
                    or not _routes._ollama_endpoint(target.endpoint) or type(body) is not bytes):
                raise ValueError('Unsupported target')
            payload = json.loads(body)
            allowed = {'model', 'messages', 'max_completion_tokens', 'reasoning_effort',
                       'stream', 'stream_options', 'temperature', 'top_p'}
            if (type(payload) is not dict or set(payload) - allowed or payload.get('model') != _MODEL
                    or payload.get('reasoning_effort') != 'none'):
                raise ValueError('Unsupported request')
            rendered = _render_conversation(payload.get('messages'))
            tokenizer = await _thread_work(self._load_tokenizer)
            if not await self._verify_runtime(target):
                raise ValueError('Runtime identity mismatch')
            encoded = await _thread_work(tokenizer.encode, rendered, add_special_tokens=False)
            count = len(encoded.ids)
            if not await self._verify_runtime(target):
                raise ValueError('Runtime identity changed')
            return TokenCount(CountKind.EXACT, count, _PROVENANCE, count_binding(target, body), _CONTEXT)
        except Exception:
            return TokenCount(CountKind.UNAVAILABLE, None)

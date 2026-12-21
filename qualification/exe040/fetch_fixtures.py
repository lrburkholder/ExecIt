"""Fetch only the two public, revision-pinned Qwen test fixtures."""
import hashlib
from pathlib import Path
from urllib.request import urlopen

_BASE = ('https://huggingface.co/Qwen/Qwen3.5-9B/resolve/'
         'cc5442c03a5c0bff0bd4c6888d9a40029c637733/')
_FIXTURES = {
    'tokenizer.json': '5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42',
    'chat_template.jinja': '9684dcb8bb705a1a52b90838d714ae635168d67937e258722185f415711ccdec',
}


def fetch_fixture(name, expected_digest, destination, *, opener=urlopen):
    with opener(_BASE + name, timeout=120) as response:
        data = response.read(50_000_001)
    if len(data) > 50_000_000 or hashlib.sha256(data).hexdigest() != expected_digest:
        raise ValueError('Qwen fixture digest mismatch or size limit exceeded')
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)


def main():
    root = Path('.venv-exe040/qwen')
    for name, digest in _FIXTURES.items():
        fetch_fixture(name, digest, root / name)
        print(f'Verified {name}')


if __name__ == '__main__':
    main()

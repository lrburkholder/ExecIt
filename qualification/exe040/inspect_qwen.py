"""Compare tokenizer metadata and identify the local test runtime, without prompts."""
import hashlib
import json
from pathlib import Path
from urllib.request import Request, urlopen

BASE = 'http://127.0.0.1:11434'
MODEL = 'exe040-qwen35:9b'
TOKENIZER = Path('.venv-exe040/qwen/tokenizer.json')


def read(path, data=None):
    request = Request(BASE + path, data=json.dumps(data).encode() if data is not None else None,
                      headers={'Content-Type': 'application/json'})
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def main():
    versions, tags = read('/api/version'), read('/api/tags')
    show, running = read('/api/show', {'model': MODEL, 'verbose': True}), read('/api/ps')
    hf = json.loads(TOKENIZER.read_bytes())
    gg = show['model_info']
    tokens, vocab = gg['tokenizer.ggml.tokens'], hf['model']['vocab']
    vocabulary_matches = sum(i < len(tokens) and tokens[i] == token for token, i in vocab.items())
    added_matches = sum(t['id'] < len(tokens) and tokens[t['id']] == t['content'] for t in hf['added_tokens'])
    matches = [item for item in tags['models'] if item['name'] == MODEL]
    loaded = [item.get('context_length') for item in running['models'] if item.get('name') == MODEL]
    result = {'server': versions['version'], 'model_digest': matches[0]['digest'] if len(matches) == 1 else None,
              'renderer': show.get('renderer'), 'parser': show.get('parser'),
              'serving_context_length': show.get('serving_context_length'),
              'loaded_context_lengths': loaded,
              'tokenizer_sha256': hashlib.sha256(TOKENIZER.read_bytes()).hexdigest(),
              'base_vocab_matches': vocabulary_matches, 'base_vocab_total': len(vocab),
              'added_matches': added_matches, 'added_total': len(hf['added_tokens']),
              'merges_match': gg['tokenizer.ggml.merges'] == hf['model']['merges'],
              'merges_total': len(hf['model']['merges']),
              'ggml_pre': gg.get('tokenizer.ggml.pre'), 'ggml_add_bos': gg.get('tokenizer.ggml.add_bos_token')}
    print(json.dumps(result))


if __name__ == '__main__':
    main()

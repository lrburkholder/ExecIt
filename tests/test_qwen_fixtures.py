import io
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from qualification.exe040.fetch_fixtures import fetch_fixture


class QwenFixtureTests(unittest.TestCase):
    def test_fixture_is_written_only_after_digest_verification(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'tokenizer.json'
            path.write_bytes(b'existing')
            def response(_url, **_kwargs):
                return io.BytesIO(b'synthetic')
            with self.assertRaises(ValueError):
                fetch_fixture('tokenizer.json', '0' * 64, path, opener=response)
            self.assertEqual(path.read_bytes(), b'existing')
            fetch_fixture('tokenizer.json', sha256(b'synthetic').hexdigest(), path, opener=response)
            self.assertEqual(path.read_bytes(), b'synthetic')


if __name__ == '__main__':
    unittest.main()

import pathlib
import tomllib
import unittest


class InstallMetadataTests(unittest.TestCase):
    def test_metadata_declares_the_tested_runtime_and_backend(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        with (root / "pyproject.toml").open("rb") as source:
            metadata = tomllib.load(source)
        self.assertEqual(metadata["project"]["name"], "execit")
        self.assertEqual(metadata["project"]["requires-python"], ">=3.14,<3.15")
        self.assertIn("pydantic-ai-slim[openai]==2.79.0", metadata["project"]["dependencies"])
        self.assertIn("httpcore2==2.18.0", metadata["project"]["dependencies"])

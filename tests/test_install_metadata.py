import pathlib
import re
import importlib.util
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]


class InstallMetadataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with (ROOT / "pyproject.toml").open("rb") as source:
            cls.project = tomllib.load(source)["project"]

    def test_metadata_declares_the_tested_runtime_and_backend(self):
        self.assertEqual(self.project["name"], "execit")
        self.assertEqual(self.project["requires-python"], ">=3.14,<3.15")
        self.assertCountEqual(self.project["dependencies"], [
            "pydantic-ai-slim[openai]==2.79.0",
            "openai==3.65.0",
            "httpx2==2.18.0",
            "httpcore2==2.18.0",
        ])

    def test_distribution_identifies_source_and_license(self):
        self.assertEqual(self.project["license"], "MIT")
        self.assertIn("LICENSE", self.project.get("license-files", []))
        self.assertEqual(self.project["urls"]["Repository"], "https://github.com/lrburkholder/ExecIt")

    def test_qwen_counter_dependency_is_optional_and_pinned(self):
        self.assertEqual(self.project["optional-dependencies"]["qwen35"], ["tokenizers==0.22.2"])

    def test_readme_install_command_matches_distribution_version(self):
        description = (ROOT / "README.md").read_text(encoding="utf-8")
        pins = re.findall(r'python -m pip install "execit==([^"]+)"', description)
        self.assertEqual(pins, [self.project["version"]])

    def test_package_description_links_work_outside_the_repository(self):
        self.assertEqual(self.project.get("readme"), "README.md")
        description = (ROOT / self.project["readme"]).read_text(encoding="utf-8")
        for link in re.findall(r"\]\(([^)]+)\)", description):
            with self.subTest(link=link):
                self.assertTrue(link.startswith(("https://", "#")), link)

    @unittest.skipUnless(importlib.util.find_spec('build') and importlib.util.find_spec('setuptools'),
                         'requires local packaging tools')
    def test_source_distribution_includes_context_qualification_material(self):
        with tempfile.TemporaryDirectory() as destination:
            subprocess.run([sys.executable, '-m', 'build', '--sdist', '--no-isolation',
                            '--outdir', destination], cwd=ROOT, check=True, capture_output=True)
            archive = next(pathlib.Path(destination).glob('*.tar.gz'))
            with tarfile.open(archive) as source:
                names = {name.split('/', 1)[1] for name in source.getnames() if '/' in name}
            for name in ('docs/exe-040-context-admission-assessment.md',
                         'qualification/exe040/Modelfile', 'qualification/exe040/boundary_qwen.py',
                         'qualification/exe040/fuzz_unicode_qwen.py',
                         'qualification/exe040/unicode_boundary_qwen.py',
                         'qualification/exe040/unicode-observations-2026-12-21.json'):
                with self.subTest(path=name):
                    self.assertIn(name, names)

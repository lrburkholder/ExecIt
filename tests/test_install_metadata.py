import pathlib
import re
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

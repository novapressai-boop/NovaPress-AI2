import re
import tempfile
import unittest
from pathlib import Path

from agents.pipeline import run_demo, validate_sources


ROOT = Path(__file__).resolve().parents[1]


class PipelineSecurityTests(unittest.TestCase):
    def test_offline_end_to_end_demo(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = run_demo(Path(tmp))
            self.assertEqual(summary["collected"], 3)
            self.assertEqual(summary["analyzed"], 3)
            self.assertEqual(summary["primary_articles"], 2)
            self.assertEqual(summary["drafts"], 2)
            self.assertIn("manual approval required", summary["publishing"])
            for name in ("news_output.json", "analyzed_news.json", "articles.json", "audit_log.jsonl"):
                self.assertTrue((Path(tmp) / name).exists(), name)

    def test_source_registry_has_no_errors(self):
        result = validate_sources()
        self.assertEqual(result["valid_sources"], 4)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["duplicates"], [])

    def test_no_hardcoded_google_api_key_pattern_in_working_tree(self):
        pattern = re.compile(r"AIza[0-9A-Za-z_-]{20,}")
        hits = []
        for path in ROOT.rglob("*"):
            if not path.is_file() or ".git" in path.parts or "__pycache__" in path.parts:
                continue
            if path.suffix.lower() in {".pyc", ".jpg", ".png", ".webp"}:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            if pattern.search(text):
                hits.append(str(path.relative_to(ROOT)))
        self.assertEqual(hits, [])

    def test_imports_have_no_network_or_key_requirement(self):
        import agents.admin_panel  # noqa: F401
        import agents.analyzer  # noqa: F401
        import agents.collector  # noqa: F401
        import agents.editorial  # noqa: F401
        import agents.marketing  # noqa: F401
        import agents.publisher  # noqa: F401
        import agents.writer  # noqa: F401
        import main  # noqa: F401


if __name__ == "__main__":
    unittest.main()

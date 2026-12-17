import json
import tempfile
import unittest
from pathlib import Path

from agents.editorial import EditorialStore
from agents.pipeline import run_demo
from agents.publisher import BloggerPublisher, LocalPublisher
from agents.quality import evaluate_article


class EditorialQualityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.output = Path(self.tmp.name)
        run_demo(self.output)
        self.store = EditorialStore(
            self.output / "articles.json",
            self.output / "published_news.json",
            self.output / "audit_log.jsonl",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_quality_gate_blocks_missing_attribution_and_unsupported_quote(self):
        article = self.store.load_articles()[0]
        article["attribution"] = ""
        article["article"] += '\n\n"This quote was never in the source material at all."'
        result = evaluate_article(article)
        self.assertFalse(result["passed"])
        self.assertIn("attribution", result["failures"])
        self.assertIn("unsupported_quotes", result["failures"])
        self.assertEqual(result["state"], "quality_hold")

    def test_approval_publish_correction_retraction_and_audit(self):
        with self.assertRaises(ValueError):
            self.store.publish("demo-tech-1")
        approved = self.store.decide("demo-tech-1", "approve", actor="tester", reason="Checked source")
        self.assertEqual(approved["state"], "approved")
        published = self.store.publish("demo-tech-1", actor="tester")
        self.assertEqual(published["state"], "published")
        self.assertEqual(len(self.store.load_published(active_only=True)), 1)

        corrected = self.store.correct(
            "demo-tech-1",
            "Correction: the lab opening details were clarified by the source.",
            actor="tester",
            reason="Source clarification",
        )
        self.assertEqual(corrected["state"], "updated")
        self.assertEqual(len(corrected["corrections"]), 1)

        retracted = self.store.retract("demo-tech-1", actor="tester", reason="Source withdrew the report")
        self.assertEqual(retracted["state"], "retracted")
        self.assertEqual(self.store.load_published(active_only=True), [])
        audit = (self.output / "audit_log.jsonl").read_text(encoding="utf-8")
        for action in ("pipeline_run", "editor_approve", "publish", "correct", "retract"):
            self.assertIn(action, audit)

    def test_hold_reject_and_schedule_states(self):
        held = self.store.decide("demo-bd-1", "hold", actor="tester", reason="Needs another source")
        self.assertEqual(held["state"], "editor_review")
        approved = self.store.decide("demo-bd-1", "approve", actor="tester")
        scheduled = self.store.schedule("demo-bd-1", "2999-01-01T00:00:00Z", actor="tester")
        self.assertEqual(scheduled["state"], "scheduled")
        with self.assertRaises(ValueError):
            self.store.publish("demo-bd-1", actor="tester")
        rejected = self.store.decide("demo-tech-1", "reject", actor="tester", reason="Not suitable")
        self.assertEqual(rejected["state"], "archived")

    def test_duplicate_slug_blocks_approval(self):
        articles = self.store.load_articles()
        articles[1]["slug"] = articles[0]["slug"]
        self.store.save_articles(articles)
        with self.assertRaises(ValueError):
            self.store.decide(articles[0]["id"], "approve", actor="tester")

    def test_publisher_requires_approval_and_blogger_stub_does_not_fake(self):
        article = self.store.load_articles()[0]
        publisher = LocalPublisher(self.output / "direct-published.json")
        self.assertFalse(publisher.publish(article))
        with self.assertRaises(RuntimeError):
            BloggerPublisher().publish(article)


if __name__ == "__main__":
    unittest.main()

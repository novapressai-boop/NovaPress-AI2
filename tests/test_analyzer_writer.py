import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from agents.analyzer import analyze_all_news, analyze_news, cluster_articles, load_keywords
from agents.writer import build_article, parse_gemini_response, process_articles


ROOT = Path(__file__).resolve().parents[1]


def demo_articles():
    return json.loads((ROOT / "data/demo/sample_articles.json").read_text(encoding="utf-8"))


class AnalyzerWriterTests(unittest.TestCase):
    def test_clustering_primary_and_corroborating(self):
        clustered = cluster_articles(demo_articles())
        tech = [item for item in clustered if item["id"].startswith("demo-tech")]
        self.assertEqual(len({item["event_cluster_id"] for item in tech}), 1)
        self.assertEqual(sum(1 for item in tech if item["is_primary"]), 1)
        primary = next(item for item in tech if item["is_primary"])
        self.assertEqual(primary["corroborating_count"], 1)
        self.assertTrue(primary["corroborating_sources"][0]["link"].startswith("https://"))

    def test_analyzer_structured_scores_flags_and_bengali(self):
        analyzed = analyze_all_news(articles=demo_articles(), write_output=False)
        tech = next(item for item in analyzed if item["id"] == "demo-tech-1")
        self.assertEqual(tech["category"], "Technology")
        self.assertTrue(tech["draft_eligible"])
        self.assertEqual(set(tech["scores"]), {"trending", "viral", "importance", "quality"})
        self.assertTrue(all(0 <= value <= 100 for value in tech["scores"].values()))
        self.assertEqual(tech["analysis"]["model_version"], "deterministic-analyzer-2.0")
        self.assertTrue(tech["entities"])
        bangla = next(item for item in analyzed if item["id"] == "demo-bd-1")
        self.assertEqual(bangla["category"], "Bangladesh")
        self.assertIn("মেট্রোরেল", bangla["matched_keywords"])

    def test_sensitive_topic_requires_human_review(self):
        article = {
            "id": "sensitive-1",
            "source": "Demo Wire",
            "category": "Bangladesh",
            "language": "en",
            "title": "Police arrest suspect after hospital fire death",
            "link": "https://example.org/sensitive",
            "canonical_url": "https://example.org/sensitive",
            "summary": "Police said a suspect was arrested after a hospital fire in Dhaka. One death was reported and an investigation is continuing.",
            "trust_tier": 2,
            "completeness_score": 0.8,
            "published_at": "2026-12-16T19:00:00Z",
        }
        result = analyze_news(article, load_keywords())
        self.assertTrue(result["requires_human_review"])
        self.assertEqual(result["state"], "editor_review")
        self.assertTrue(any(flag.startswith("sensitive:") for flag in result["review_flags"]))

    def test_writer_fallback_seo_schema_image_and_quality(self):
        analyzed = analyze_all_news(articles=demo_articles(), write_output=False)
        drafts = process_articles(analyzed, write_output=False)
        self.assertEqual(len(drafts), 2)
        draft = next(item for item in drafts if item["id"] == "demo-tech-1")
        self.assertEqual(draft["writer_mode"], "deterministic")
        self.assertTrue(20 <= len(draft["seo_title"]) <= 75)
        self.assertTrue(70 <= len(draft["meta_description"]) <= 180)
        self.assertRegex(draft["slug"], r"^[a-z0-9-]+$")
        self.assertGreaterEqual(len(draft["tags"]), 2)
        self.assertEqual(draft["faq"], [])
        self.assertGreaterEqual(draft["reading_time_minutes"], 1)
        self.assertEqual(draft["schema"]["@type"], "NewsArticle")
        self.assertTrue(draft["image"]["featured_image_prompt"])
        self.assertTrue(draft["image"]["social_thumbnail_prompt"])
        self.assertTrue(draft["image"]["alt_text"])
        self.assertEqual(draft["image"]["provenance"]["review_status"], "pending")
        self.assertTrue(draft["quality_passed"])
        self.assertEqual(draft["state"], "editor_review")
        self.assertIn("Demo Technology Wire", draft["article"])

    def test_writer_without_gemini_key_does_not_crash(self):
        analyzed = analyze_all_news(articles=demo_articles(), write_output=False)
        with patch.dict(os.environ, {}, clear=True):
            draft = build_article(analyzed[0], use_gemini=True)
        self.assertEqual(draft["writer_mode"], "deterministic")

    def test_parse_gemini_response_robustly(self):
        payload = {
            "title": "A grounded title for the story",
            "meta_description": "A grounded meta description for the story.",
            "article": "Article body.",
            "tags": ["technology"],
            "image_prompt": "Editorial illustration.",
        }
        self.assertEqual(parse_gemini_response("```json\n" + json.dumps(payload) + "\n```"), payload)
        self.assertIsNone(parse_gemini_response("not json"))


if __name__ == "__main__":
    unittest.main()

import json
import tempfile
import unittest
from pathlib import Path

from agents.collector import FetchResult, NewsCollector, load_source_registry, normalize_entry, parse_feed_content


RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">
  <channel>
    <title>Demo Feed</title>
    <link>https://example.org/</link>
    <item>
      <title>Dhaka technology update</title>
      <link>https://example.org/story?utm_source=rss&amp;id=7</link>
      <guid>story-7</guid>
      <description>&lt;p&gt;A technology update from &lt;b&gt;Dhaka&lt;/b&gt;.&lt;/p&gt;</description>
      <pubDate>Thu, 17 Dec 2026 01:00:00 +0600</pubDate>
      <author>Reporter One</author>
      <category>Technology</category>
      <media:content url="https://example.org/images/story.jpg" medium="image" width="1200" height="675" />
    </item>
    <item>
      <title>Second story</title>
      <link>https://example.org/second</link>
      <description>Second summary.</description>
      <pubDate>Thu, 17 Dec 2026 02:00:00 +0600</pubDate>
    </item>
  </channel>
</rss>
"""


class CollectorTests(unittest.TestCase):
    def test_registry_validation_and_duplicate_feed_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.json").write_text(
                json.dumps(
                    [
                        {"name": "Demo", "rss": "https://example.org/feed/?utm_source=x", "category": "Technology", "language": "en"},
                        {"name": "Demo Copy", "rss": "https://example.org/feed", "category": "Technology", "language": "en"},
                        {"name": "Broken", "rss": "not-a-url", "category": "Technology", "language": "en"},
                    ]
                ),
                encoding="utf-8",
            )
            (root / "women.json").write_text("{}", encoding="utf-8")
            registry = load_source_registry(root)
            self.assertEqual(len(registry["sources"]), 1)
            self.assertEqual(len(registry["duplicates"]), 1)
            self.assertEqual(len(registry["errors"]), 1)

    def test_parse_and_normalize_rss(self):
        meta, entries = parse_feed_content(RSS)
        self.assertEqual(meta["title"], "Demo Feed")
        self.assertEqual(len(entries), 2)
        source = {
            "source_id": "demo",
            "name": "Demo Wire",
            "domain": "example.org",
            "feed_url": "https://example.org/feed.xml",
            "category": "Technology",
            "language": "en",
            "trust_tier": 2,
            "attribution_template": "Source: Demo Wire",
        }
        article = normalize_entry(entries[0], source)
        self.assertIsNotNone(article)
        self.assertEqual(article["canonical_url"], "https://example.org/story?id=7")
        self.assertEqual(article["published_at"], "2026-12-16T19:00:00Z")
        self.assertEqual(article["summary"], "A technology update from Dhaka.")
        self.assertEqual(article["featured_image_url"], "https://example.org/images/story.jpg")
        self.assertTrue(article["fingerprint"])
        self.assertEqual(article["attribution"], "Source: Demo Wire")

    def test_collect_returns_articles_limits_and_health(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sources = root / "sources"
            sources.mkdir()
            (sources / "tech.json").write_text(
                json.dumps([{"name": "Demo", "rss": "https://example.org/feed.xml", "category": "Technology", "language": "en"}]),
                encoding="utf-8",
            )
            output = root / "out" / "news.json"

            def fetcher(url, headers, timeout, max_bytes):
                self.assertGreater(timeout, 0)
                return FetchResult(200, RSS, {"etag": "abc"}, url, 12)

            collector = NewsCollector(sources, output, max_per_source=1, fetcher=fetcher)
            articles = collector.collect_news()
            self.assertEqual(len(articles), 1)
            self.assertEqual(articles[0]["title"], "Second story")
            self.assertTrue(output.exists())
            health = json.loads((root / "out" / "source_health.json").read_text(encoding="utf-8"))
            self.assertEqual(health["sources"][0]["status"], "active")
            self.assertEqual(health["sources"][0]["entries_kept"], 1)

    def test_failed_collect_preserves_previous_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sources = root / "sources"
            sources.mkdir()
            (sources / "tech.json").write_text(
                json.dumps([{"name": "Demo", "rss": "https://example.org/feed.xml", "category": "Technology", "language": "en"}]),
                encoding="utf-8",
            )
            output = root / "news.json"
            output.write_text(json.dumps([{"id": "old"}]), encoding="utf-8")

            def fetcher(url, headers, timeout, max_bytes):
                return FetchResult(503, b"down", {}, url, 5)

            collector = NewsCollector(sources, output, fetcher=fetcher)
            self.assertEqual(collector.collect_news(), [])
            self.assertEqual(json.loads(output.read_text(encoding="utf-8")), [{"id": "old"}])
            self.assertEqual(collector.health[0]["status"], "degraded")


if __name__ == "__main__":
    unittest.main()

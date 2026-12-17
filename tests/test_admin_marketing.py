import json
import tempfile
import unittest
from pathlib import Path

from agents.admin_panel import AdminApp
from agents.marketing import (
    attempt_delivery,
    destination_status,
    enqueue_marketing,
    load_outbox,
    load_settings,
    save_settings,
)
from agents.pipeline import run_demo


class AdminMarketingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.output = Path(self.tmp.name)
        run_demo(self.output)
        self.app = AdminApp(self.output)

    def tearDown(self):
        self.tmp.cleanup()

    def test_admin_dashboard_articles_settings_and_actions(self):
        status, _, body = self.app.handle("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("Dashboard", body)
        status, _, body = self.app.handle("GET", "/articles")
        self.assertEqual(status, 200)
        self.assertIn("demo-tech-1", body)
        status, _, body = self.app.handle("GET", "/settings")
        self.assertEqual(status, 200)
        self.assertIn("Do not enter passwords or raw tokens", body)
        self.assertIn("Blogger / Blogspot", body)

        status, headers, _ = self.app.handle(
            "POST",
            "/articles/demo-tech-1/approve",
            form={"csrf": [self.app.csrf_token], "reason": ["Checked"]},
        )
        self.assertEqual(status, 303)
        self.assertIn("/article?id=demo-tech-1", headers["Location"])
        status, _, _ = self.app.handle(
            "POST",
            "/articles/demo-tech-1/publish",
            form={"csrf": [self.app.csrf_token]},
        )
        self.assertEqual(status, 303)
        published = json.loads((self.output / "published_news.json").read_text(encoding="utf-8"))
        self.assertEqual(published[0]["state"], "published")

    def test_admin_csrf_and_token_auth(self):
        status, _, _ = self.app.handle("POST", "/articles/demo-tech-1/approve", form={"csrf": ["wrong"]})
        self.assertEqual(status, 403)
        protected = AdminApp(self.output, admin_token="test-token")
        status, _, body = protected.handle("GET", "/")
        self.assertEqual(status, 401)
        self.assertIn("Admin token required", body)
        status, _, body = protected.handle("GET", "/", headers={"X-Admin-Token": "test-token"})
        self.assertEqual(status, 200)
        self.assertIn("Dashboard", body)

    def test_settings_reject_secrets_and_blogger_url_is_changeable(self):
        settings = {
            "publishing": {"blogger_blog_url": "https://temporary-test.blogspot.com", "blogger_enabled": True},
            "marketing": {"facebook": {"enabled": True, "handle_or_url": "https://facebook.com/example"}},
        }
        saved = save_settings(settings, self.output / "admin_settings.json")
        self.assertEqual(saved["publishing"]["blogger_blog_url"], "https://temporary-test.blogspot.com")
        loaded = load_settings(
            self.output / "admin_settings.json",
            environ={"BLOGGER_BLOG_URL": "https://changed-later.blogspot.com"},
        )
        self.assertEqual(loaded["publishing"]["blogger_blog_url"], "https://changed-later.blogspot.com")
        with self.assertRaises(ValueError):
            save_settings({"publishing": {"blogger_blog_url": "not-a-url"}}, self.output / "bad.json")

    def test_destination_status_and_outbox_do_not_fake_delivery(self):
        statuses = {item["destination"]: item for item in destination_status(environ={})}
        self.assertEqual(statuses["blogger"]["status"], "not_configured")
        self.assertFalse(statuses["x"]["adapter_ready"])
        self.assertIn("paid tier", statuses["x"]["cost_risk"])

        self.app.store.decide("demo-tech-1", "approve", actor="tester")
        article = next(item for item in self.app.store.load_articles() if item["id"] == "demo-tech-1")
        records = enqueue_marketing(
            article,
            ["blogger", "facebook", "medium"],
            outbox_file=self.output / "marketing_outbox.json",
            settings=load_settings(self.output / "admin_settings.json", environ={}),
            actor="tester",
        )
        self.assertEqual(len(records), 3)
        self.assertTrue(all(record["status"] == "blocked_not_configured" for record in records))
        self.assertTrue(all(not record["delivery"]["attempted"] for record in records))
        self.assertEqual(len(load_outbox(self.output / "marketing_outbox.json")), 3)
        delivery = attempt_delivery(records[0])
        self.assertFalse(delivery["attempted"])
        self.assertFalse(delivery["succeeded"])


if __name__ == "__main__":
    unittest.main()

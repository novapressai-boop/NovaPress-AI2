"""Local, editor-approved publishing for NovaPress AI.

External Blogger/social publishing is deliberately represented by explicit
adapter stubs: they raise a configuration error instead of pretending to
publish.  The working MVP publisher writes only approved, quality-passing
articles to a local JSON store.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import config
from agents.common import append_audit_event, atomic_write_json, iso_utc, read_json
from agents.quality import evaluate_article


class LocalPublisher:
    def __init__(
        self,
        published_file: str | Path | None = None,
        *,
        audit_file: str | Path | None = None,
    ) -> None:
        self.published_file = Path(published_file or config.PUBLISHED_FILE)
        self.output_dir = self.published_file.parent
        self.audit_file = Path(audit_file) if audit_file is not None else None

    def load_published(self) -> list[dict[str, Any]]:
        data = read_json(self.published_file, default=[])
        return data if isinstance(data, list) else []

    def save_published(self, news: list[dict[str, Any]]) -> Path:
        return atomic_write_json(self.published_file, news)

    def publish_record(self, article: dict[str, Any], *, actor: str = "editor") -> dict[str, Any]:
        if not isinstance(article, dict):
            raise ValueError("Article must be a JSON object")
        state = str(article.get("state") or article.get("status") or "")
        if state not in {"approved", "scheduled"}:
            raise ValueError("Only an editor-approved or scheduled article may be published")
        quality = evaluate_article(article)
        if not quality["passed"]:
            raise ValueError(f"Quality gate failed: {', '.join(quality['failures'])}")
        published = self.load_published()
        article_id = article.get("id")
        for item in published:
            if article_id and item.get("id") == article_id and item.get("state") != "retracted":
                raise ValueError("Article is already published")
        record = copy.deepcopy(article)
        record["quality"] = quality
        record["quality_passed"] = True
        record["published_by"] = actor
        record["published_at"] = iso_utc()
        record["state"] = "published"
        record["status"] = "published"
        published.append(record)
        self.save_published(published)
        if self.audit_file is not None:
            append_audit_event(
                self.audit_file,
                action="publish",
                actor=actor,
                article_id=str(article_id) if article_id else None,
                before=state,
                after="published",
            )
        return record

    def publish(self, article: dict[str, Any], *, actor: str = "editor") -> bool:
        """Legacy boolean interface; returns False instead of raising."""

        try:
            self.publish_record(article, actor=actor)
            return True
        except Exception:
            return False


# Backwards-compatible name used by the original project.
Publisher = LocalPublisher


class BloggerPublisher:
    """Optional future adapter; requires user-owned Blogger credentials."""

    def __init__(self, blog_id: str | None = None, access_token: str | None = None) -> None:
        self.blog_id = blog_id or os.environ.get("BLOGGER_BLOG_ID", "")
        self.access_token = access_token or os.environ.get("BLOGGER_ACCESS_TOKEN", "")

    def publish(self, article: dict[str, Any], *, actor: str = "editor") -> bool:
        raise RuntimeError(
            "Blogger publishing is not configured in the local MVP. "
            "Provide user-owned Blogger credentials through a secure environment "
            "and implement/approve the adapter before use."
        )


class SocialPublisher:
    """Optional future adapter; no social account is connected by default."""

    def publish(self, article: dict[str, Any], *, actor: str = "editor") -> bool:
        raise RuntimeError(
            "Social publishing is not configured in the local MVP. "
            "Connect a user-owned social account and approve the adapter before use."
        )


def publish(article: dict[str, Any], *, actor: str = "editor") -> bool:
    return LocalPublisher(audit_file=config.AUDIT_LOG_FILE).publish(article, actor=actor)


if __name__ == "__main__":
    print("NovaPress AI local publisher: editor approval is required before publishing.")

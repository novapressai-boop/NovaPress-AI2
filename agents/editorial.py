"""Editorial review queue, scheduling, corrections, and retractions."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import config
from agents.common import append_audit_event, atomic_write_json, iso_utc, parse_datetime, read_json, utc_now
from agents.publisher import LocalPublisher
from agents.quality import apply_quality_gate, evaluate_article


class EditorialStore:
    def __init__(
        self,
        articles_file: str | Path | None = None,
        published_file: str | Path | None = None,
        audit_file: str | Path | None = None,
    ) -> None:
        self.articles_file = Path(articles_file or config.ARTICLES_FILE)
        self.published_file = Path(published_file or config.PUBLISHED_FILE)
        self.audit_file = Path(audit_file or config.AUDIT_LOG_FILE)
        self.publisher = LocalPublisher(self.published_file)

    def load_articles(self) -> list[dict[str, Any]]:
        data = read_json(self.articles_file, default=[])
        return data if isinstance(data, list) else []

    def save_articles(self, articles: list[dict[str, Any]]) -> Path:
        return atomic_write_json(self.articles_file, articles)

    def load_published(self, *, active_only: bool = False) -> list[dict[str, Any]]:
        records = self.publisher.load_published()
        if active_only:
            return [item for item in records if item.get("state") in {"published", "updated"}]
        return records

    @staticmethod
    def _find_index(records: list[dict[str, Any]], article_id: str) -> int:
        for index, item in enumerate(records):
            if str(item.get("id")) == str(article_id) or str(item.get("slug")) == str(article_id):
                return index
        raise KeyError(f"Article not found: {article_id}")

    def list_queue(self, *, state: str | None = None) -> list[dict[str, Any]]:
        articles = self.load_articles()
        if state:
            articles = [item for item in articles if item.get("state") == state]
        return [
            {
                "id": item.get("id"),
                "slug": item.get("slug"),
                "title": item.get("title"),
                "category": item.get("category"),
                "source": item.get("source"),
                "state": item.get("state"),
                "quality_passed": item.get("quality_passed"),
                "review_flags": item.get("review_flags") or [],
                "scheduled_for": item.get("scheduled_for"),
            }
            for item in articles
        ]

    def decide(
        self,
        article_id: str,
        decision: str,
        *,
        actor: str = "editor",
        reason: str = "",
    ) -> dict[str, Any]:
        decision = decision.casefold().strip()
        if decision not in {"approve", "reject", "hold"}:
            raise ValueError("Decision must be approve, reject, or hold")
        articles = self.load_articles()
        index = self._find_index(articles, article_id)
        article = articles[index]
        before = {"state": article.get("state"), "editorial": copy.deepcopy(article.get("editorial") or {})}
        quality = evaluate_article(article)
        article["quality"] = quality
        article["quality_passed"] = quality["passed"]
        if decision == "approve":
            duplicate_slug = any(
                item.get("slug") == article.get("slug") and str(item.get("id")) != str(article.get("id"))
                for item in articles + self.load_published()
                if article.get("slug")
            )
            if duplicate_slug:
                raise ValueError(f"Cannot approve; duplicate slug already exists: {article.get('slug')}")
            if not quality["passed"]:
                article["state"] = "quality_hold"
                article["status"] = "quality_hold"
                self.save_articles(articles)
                raise ValueError(f"Cannot approve; quality gate failed: {', '.join(quality['failures'])}")
            article["state"] = "approved"
        elif decision == "reject":
            article["state"] = "archived"
        else:
            article["state"] = "quality_hold" if not quality["passed"] else "editor_review"
        article["status"] = article["state"]
        article["editorial"] = {
            "decision": {"approve": "approved", "reject": "rejected", "hold": "hold"}[decision],
            "reason": reason,
            "actor": actor,
            "decided_at": iso_utc(),
        }
        articles[index] = article
        self.save_articles(articles)
        append_audit_event(
            self.audit_file,
            action=f"editor_{decision}",
            actor=actor,
            article_id=str(article.get("id")),
            reason=reason,
            before=before,
            after={"state": article["state"], "editorial": article["editorial"]},
        )
        return article

    def schedule(
        self,
        article_id: str,
        scheduled_for: str,
        *,
        actor: str = "editor",
        reason: str = "",
    ) -> dict[str, Any]:
        moment = parse_datetime(scheduled_for)
        if moment is None:
            raise ValueError("scheduled_for must be a parseable date/time")
        articles = self.load_articles()
        index = self._find_index(articles, article_id)
        article = articles[index]
        if article.get("state") != "approved":
            raise ValueError("Only an approved article may be scheduled")
        before = article.get("state")
        article["scheduled_for"] = iso_utc(moment)
        article["state"] = "scheduled"
        article["status"] = "scheduled"
        articles[index] = article
        self.save_articles(articles)
        append_audit_event(
            self.audit_file,
            action="schedule",
            actor=actor,
            article_id=str(article.get("id")),
            reason=reason,
            before=before,
            after={"state": "scheduled", "scheduled_for": article["scheduled_for"]},
        )
        return article

    def publish(self, article_id: str, *, actor: str = "editor", reason: str = "") -> dict[str, Any]:
        articles = self.load_articles()
        index = self._find_index(articles, article_id)
        article = articles[index]
        if article.get("state") == "scheduled":
            scheduled_for = parse_datetime(article.get("scheduled_for"))
            if scheduled_for and scheduled_for > utc_now():
                raise ValueError(f"Article is scheduled for {article.get('scheduled_for')}")
        before = article.get("state")
        record = self.publisher.publish_record(article, actor=actor)
        article["state"] = "published"
        article["status"] = "published"
        article["published_at"] = record["published_at"]
        article["published_by"] = actor
        articles[index] = article
        self.save_articles(articles)
        append_audit_event(
            self.audit_file,
            action="publish",
            actor=actor,
            article_id=str(article.get("id")),
            reason=reason,
            before=before,
            after="published",
        )
        return record

    def publish_due(self, *, actor: str = "editor") -> list[dict[str, Any]]:
        published: list[dict[str, Any]] = []
        for item in self.list_queue(state="scheduled"):
            scheduled_for = parse_datetime(item.get("scheduled_for"))
            if scheduled_for and scheduled_for <= utc_now():
                published.append(self.publish(str(item["id"]), actor=actor, reason="Scheduled publication due"))
        return published

    def correct(
        self,
        article_id: str,
        correction: str,
        *,
        actor: str = "editor",
        reason: str = "",
        updates: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not correction.strip():
            raise ValueError("Correction text is required")
        articles = self.load_articles()
        article_index = self._find_index(articles, article_id)
        published = self.publisher.load_published()
        published_index = self._find_index(published, article_id)
        if published[published_index].get("state") not in {"published", "updated"}:
            raise ValueError("Only a published article may be corrected")
        allowed_updates = {"title", "seo_title", "meta_description", "article", "body", "tags"}
        clean_updates = {key: value for key, value in (updates or {}).items() if key in allowed_updates}
        event = {
            "correction": correction.strip(),
            "reason": reason,
            "actor": actor,
            "corrected_at": iso_utc(),
            "updated_fields": sorted(clean_updates),
        }
        for records, index in ((articles, article_index), (published, published_index)):
            record = records[index]
            before_state = record.get("state")
            record.update(copy.deepcopy(clean_updates))
            if "article" in clean_updates and "body" not in clean_updates:
                record["body"] = clean_updates["article"]
            if "body" in clean_updates and "article" not in clean_updates:
                record["article"] = clean_updates["body"]
            record.setdefault("corrections", []).append(copy.deepcopy(event))
            record["correction_notice"] = correction.strip()
            record["state"] = "updated"
            record["status"] = "updated"
            record["updated_at"] = event["corrected_at"]
            records[index] = record
            if records is published:
                before = before_state
        self.save_articles(articles)
        self.publisher.save_published(published)
        append_audit_event(
            self.audit_file,
            action="correct",
            actor=actor,
            article_id=str(article_id),
            reason=reason or correction,
            before=before,
            after={"state": "updated", "correction": event},
        )
        return published[published_index]

    def retract(
        self,
        article_id: str,
        *,
        actor: str = "editor",
        reason: str,
    ) -> dict[str, Any]:
        if not reason.strip():
            raise ValueError("Retraction reason is required")
        articles = self.load_articles()
        article_index = self._find_index(articles, article_id)
        published = self.publisher.load_published()
        published_index = self._find_index(published, article_id)
        if published[published_index].get("state") not in {"published", "updated"}:
            raise ValueError("Only a published article may be retracted")
        before = published[published_index].get("state")
        notice = {
            "reason": reason.strip(),
            "actor": actor,
            "retracted_at": iso_utc(),
        }
        for records, index in ((articles, article_index), (published, published_index)):
            record = records[index]
            record["state"] = "retracted"
            record["status"] = "retracted"
            record["retraction"] = copy.deepcopy(notice)
            record["retraction_notice"] = reason.strip()
            records[index] = record
        self.save_articles(articles)
        self.publisher.save_published(published)
        append_audit_event(
            self.audit_file,
            action="retract",
            actor=actor,
            article_id=str(article_id),
            reason=reason,
            before=before,
            after={"state": "retracted", "retraction": notice},
        )
        return published[published_index]

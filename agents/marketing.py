"""Publishing/marketing destination settings and a local outbox.

No password or raw token is accepted or stored here.  Non-secret settings
(blog URL, public handles, enabled flags) may be saved locally; credentials
must live in environment variables or a future OAuth flow.  Adapters in
this MVP never fake a successful external post.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import config
from agents.common import append_audit_event, atomic_write_json, iso_utc, read_json, sha256_text


DESTINATIONS: dict[str, dict[str, Any]] = {
    "blogger": {
        "label": "Blogger / Blogspot",
        "kind": "publishing",
        "env": ["BLOGGER_BLOG_ID", "BLOGGER_ACCESS_TOKEN"],
        "optional_env": ["BLOGGER_BLOG_URL"],
        "setup": "Requires a user-owned blog, Google OAuth, and an approved Blogger adapter.",
        "cost_risk": "Blogspot hosting is free, but API/OAuth setup and quotas still apply.",
    },
    "facebook": {
        "label": "Facebook Page",
        "kind": "marketing",
        "env": ["FACEBOOK_PAGE_ID", "FACEBOOK_PAGE_ACCESS_TOKEN"],
        "setup": "Requires a Facebook Page, Meta app, permissions, and possible app review.",
        "cost_risk": "Meta API access can require app review; policies and quotas apply.",
    },
    "x": {
        "label": "X",
        "kind": "marketing",
        "env": ["X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET"],
        "setup": "Requires an X developer app and user-context OAuth credentials.",
        "cost_risk": "X API access may require a paid tier depending on current plan and volume.",
    },
    "instagram": {
        "label": "Instagram",
        "kind": "marketing",
        "env": ["INSTAGRAM_BUSINESS_ACCOUNT_ID", "INSTAGRAM_ACCESS_TOKEN"],
        "setup": "Requires a professional Instagram account linked through Meta and possible app review.",
        "cost_risk": "Meta app review, permissions, media requirements, and quotas apply.",
    },
    "threads": {
        "label": "Threads",
        "kind": "marketing",
        "env": ["THREADS_USER_ID", "THREADS_ACCESS_TOKEN"],
        "setup": "Requires a Threads/Meta developer app and OAuth authorization.",
        "cost_risk": "Platform approval, permissions, and quotas may apply.",
    },
    "medium": {
        "label": "Medium",
        "kind": "marketing",
        "env": ["MEDIUM_INTEGRATION_TOKEN", "MEDIUM_AUTHOR_ID"],
        "setup": "Requires a Medium account and an integration/OAuth flow supported by Medium.",
        "cost_risk": "Medium API/integration availability and account rules may limit automation.",
    },
}

_SECRET_KEY_PATTERN = re.compile(r"(password|passwd|secret|token|api[_-]?key|access[_-]?key|private)", re.I)


def default_settings() -> dict[str, Any]:
    return {
        "publishing": {"blogger_blog_url": "", "blogger_enabled": False},
        "marketing": {
            destination: {"enabled": False, "handle_or_url": ""}
            for destination in DESTINATIONS
            if destination != "blogger"
        },
    }


def load_settings(
    settings_file: str | Path | None = None,
    *,
    environ: dict[str, str] | None = None,
) -> dict[str, Any]:
    path = Path(settings_file or (config.OUTPUT_DIR / "admin_settings.json"))
    data = read_json(path, default={})
    settings = default_settings()
    if isinstance(data, dict):
        if isinstance(data.get("publishing"), dict):
            settings["publishing"].update(
                {key: value for key, value in data["publishing"].items() if not _SECRET_KEY_PATTERN.search(str(key))}
            )
        if isinstance(data.get("marketing"), dict):
            for destination, values in data["marketing"].items():
                if destination in settings["marketing"] and isinstance(values, dict):
                    settings["marketing"][destination].update(
                        {key: value for key, value in values.items() if not _SECRET_KEY_PATTERN.search(str(key))}
                    )
    env = environ if environ is not None else os.environ
    # A test Blogger URL is temporary, changeable configuration.  Environment
    # configuration wins over the saved non-secret admin setting.
    if env.get("BLOGGER_BLOG_URL"):
        settings["publishing"]["blogger_blog_url"] = str(env["BLOGGER_BLOG_URL"]).strip()
        settings["publishing"]["blogger_enabled"] = True
        settings["publishing"]["blogger_url_source"] = "environment_test_or_runtime_config"
    return settings


def save_settings(settings: dict[str, Any], settings_file: str | Path | None = None) -> dict[str, Any]:
    """Save only non-secret destination settings."""

    cleaned = default_settings()
    publishing = settings.get("publishing") if isinstance(settings, dict) else {}
    if isinstance(publishing, dict):
        blog_url = str(publishing.get("blogger_blog_url") or "").strip()
        if blog_url and urlparse(blog_url).scheme not in {"http", "https"}:
            raise ValueError("Blogger blog URL must start with http:// or https://")
        cleaned["publishing"] = {
            "blogger_blog_url": blog_url,
            "blogger_enabled": bool(publishing.get("blogger_enabled")),
        }
    marketing = settings.get("marketing") if isinstance(settings, dict) else {}
    if isinstance(marketing, dict):
        for destination in cleaned["marketing"]:
            values = marketing.get(destination) if isinstance(marketing.get(destination), dict) else {}
            cleaned["marketing"][destination] = {
                "enabled": bool(values.get("enabled")),
                "handle_or_url": str(values.get("handle_or_url") or "").strip()[:300],
            }
    # Defence in depth: never persist secret-looking keys, even if a caller
    # accidentally passes them in a nested structure.
    def assert_no_secrets(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if _SECRET_KEY_PATTERN.search(str(key)):
                    raise ValueError(f"Secret-looking setting is not allowed: {key}")
                assert_no_secrets(item)
        elif isinstance(value, list):
            for item in value:
                assert_no_secrets(item)

    assert_no_secrets(cleaned)
    path = Path(settings_file or (config.OUTPUT_DIR / "admin_settings.json"))
    atomic_write_json(path, cleaned)
    return cleaned


def destination_status(
    settings: dict[str, Any] | None = None,
    *,
    environ: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    settings = settings or default_settings()
    env = environ if environ is not None else os.environ
    statuses: list[dict[str, Any]] = []
    for destination, spec in DESTINATIONS.items():
        present = [name for name in spec["env"] if bool(env.get(name))]
        missing = [name for name in spec["env"] if not env.get(name)]
        if destination == "blogger":
            enabled = bool(settings.get("publishing", {}).get("blogger_enabled"))
            public_setting = settings.get("publishing", {}).get("blogger_blog_url", "")
        else:
            values = settings.get("marketing", {}).get(destination, {})
            enabled = bool(values.get("enabled"))
            public_setting = values.get("handle_or_url", "")
        if missing:
            status = "not_configured"
        else:
            status = "credentials_present_adapter_pending"
        statuses.append(
            {
                "destination": destination,
                "label": spec["label"],
                "kind": spec["kind"],
                "enabled": enabled,
                "public_setting": public_setting,
                "status": status,
                "adapter_ready": False,
                "required_env": list(spec["env"]),
                "optional_env": list(spec.get("optional_env") or []),
                "present_env": present + [name for name in spec.get("optional_env") or [] if env.get(name)],
                "missing_env": missing,
                "setup": spec["setup"],
                "cost_risk": spec["cost_risk"],
            }
        )
    return statuses


def load_outbox(outbox_file: str | Path | None = None) -> list[dict[str, Any]]:
    data = read_json(Path(outbox_file or (config.OUTPUT_DIR / "marketing_outbox.json")), default=[])
    return data if isinstance(data, list) else []


def enqueue_marketing(
    article: dict[str, Any],
    destinations: list[str],
    *,
    outbox_file: str | Path | None = None,
    settings: dict[str, Any] | None = None,
    actor: str = "editor",
    audit_file: str | Path | None = None,
) -> list[dict[str, Any]]:
    if article.get("state") not in {"approved", "scheduled", "published", "updated"}:
        raise ValueError("Only approved/scheduled/published articles may enter the marketing outbox")
    unknown = [item for item in destinations if item not in DESTINATIONS]
    if unknown:
        raise ValueError(f"Unknown destinations: {', '.join(unknown)}")
    statuses = {item["destination"]: item for item in destination_status(settings)}
    outbox = load_outbox(outbox_file)
    created: list[dict[str, Any]] = []
    for destination in destinations:
        existing = next(
            (
                item
                for item in outbox
                if item.get("article_id") == article.get("id")
                and item.get("destination") == destination
                and item.get("status") in {"queued_local", "blocked_not_configured", "blocked_adapter_pending"}
            ),
            None,
        )
        if existing:
            created.append(existing)
            continue
        status = statuses[destination]
        record = {
            "id": "outbox-" + sha256_text(article.get("id"), destination, iso_utc())[:16],
            "article_id": article.get("id"),
            "article_slug": article.get("slug"),
            "destination": destination,
            "status": "blocked_not_configured" if status["missing_env"] else "blocked_adapter_pending",
            "created_at": iso_utc(),
            "created_by": actor,
            "payload": {
                "title": article.get("title"),
                "description": article.get("meta_description"),
                "url_path": f"/articles/{article.get('slug')}" if article.get("slug") else None,
                "tags": article.get("tags") or [],
                "source_attribution": article.get("attribution"),
            },
            "delivery": {
                "attempted": False,
                "succeeded": False,
                "message": "Recorded locally only; no external post was attempted or faked.",
                "missing_env": status["missing_env"],
                "setup": status["setup"],
            },
        }
        outbox.append(record)
        created.append(record)
    atomic_write_json(Path(outbox_file or (config.OUTPUT_DIR / "marketing_outbox.json")), outbox)
    if audit_file is not None:
        append_audit_event(
            audit_file,
            action="marketing_enqueue",
            actor=actor,
            article_id=str(article.get("id")),
            details={"destinations": destinations, "external_post_attempted": False},
        )
    return created


def attempt_delivery(record: dict[str, Any]) -> dict[str, Any]:
    """Explicitly refuse to fake delivery through an unfinished adapter."""

    destination = str(record.get("destination") or "")
    if destination not in DESTINATIONS:
        raise ValueError(f"Unknown destination: {destination}")
    return {
        "destination": destination,
        "attempted": False,
        "succeeded": False,
        "status": "blocked_adapter_pending",
        "message": DESTINATIONS[destination]["setup"],
    }

"""Deterministic quality gate for NovaPress AI drafts.

The gate is intentionally conservative and editor-first: a draft may be
created automatically, but it cannot be approved/published through the
local workflow when a blocking check fails.  Sensitive stories always
require a human editor even when every mechanical check passes.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlparse

from agents.common import canonical_category, iso_utc, normalize_title, word_count


CLICKBAIT_PHRASES = (
    "you won't believe",
    "you wont believe",
    "shocking truth",
    "must see",
    "secret revealed",
    "চমকে যাবেন",
    "বিশ্বাস করবেন না",
)


def _check(name: str, passed: bool, message: str, *, severity: str = "block") -> dict[str, Any]:
    return {"name": name, "passed": bool(passed), "severity": severity, "message": message}


def _quoted_strings(text: str) -> list[str]:
    quotes: list[str] = []
    for pattern in (r"“([^”]{4,})”", r'"([^"\n]{4,})"', r"‘([^’]{4,})’"):
        quotes.extend(match.strip() for match in re.findall(pattern, text or ""))
    return quotes


def evaluate_article(article: dict[str, Any]) -> dict[str, Any]:
    """Evaluate one writer draft and return checks plus a workflow state."""

    if not isinstance(article, dict):
        return {
            "passed": False,
            "state": "quality_hold",
            "requires_human_review": True,
            "checks": [_check("article_type", False, "Article must be a JSON object")],
            "failures": ["article_type"],
            "warnings": [],
            "checked_at": iso_utc(),
        }

    seo = article.get("seo") if isinstance(article.get("seo"), dict) else {}
    title = str(article.get("seo_title") or seo.get("title") or article.get("title") or "").strip()
    meta = str(article.get("meta_description") or seo.get("meta_description") or "").strip()
    slug = str(article.get("slug") or seo.get("slug") or "").strip()
    body = str(article.get("article") or article.get("body") or "").strip()
    source_name = str(article.get("source") or "").strip()
    source_link = str(article.get("canonical_url") or article.get("link") or article.get("source_url") or "").strip()
    attribution = str(article.get("attribution") or "").strip()
    category = canonical_category(article.get("category"), default="")
    language = str(article.get("language") or "").strip().casefold()
    analysis = article.get("analysis") if isinstance(article.get("analysis"), dict) else {}
    flags = set(article.get("review_flags") or analysis.get("review_flags") or [])
    sensitive = bool(article.get("requires_human_review") or analysis.get("requires_human_review") or flags)
    image = article.get("image") if isinstance(article.get("image"), dict) else {}
    alt_text = str(image.get("alt_text") or article.get("image_alt") or "").strip()
    schema = article.get("schema") or seo.get("schema") or {}
    tags = article.get("tags") if isinstance(article.get("tags"), list) else []
    reading_time = article.get("reading_time_minutes") or seo.get("reading_time_minutes")

    checks: list[dict[str, Any]] = []
    checks.append(_check("title_present", len(title) >= 10, "SEO title must be at least 10 characters"))
    checks.append(
        _check(
            "seo_title_length",
            20 <= len(title) <= 75,
            f"SEO title length is {len(title)} characters; target 50–65 where practical",
            severity="warn" if 20 <= len(title) <= 75 else "block",
        )
    )
    checks.append(
        _check(
            "meta_description_length",
            70 <= len(meta) <= 180,
            f"Meta description length is {len(meta)} characters; target 140–160 where practical",
            severity="warn" if 70 <= len(meta) <= 180 else "block",
        )
    )
    checks.append(
        _check(
            "slug_valid",
            bool(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug)),
            "Slug must be lowercase ASCII words separated by hyphens",
        )
    )
    checks.append(_check("body_present", word_count(body) >= 35, "Draft body is too short or missing"))
    checks.append(_check("source_name", bool(source_name), "Original source name is required"))
    checks.append(
        _check(
            "source_link",
            urlparse(source_link).scheme in {"http", "https"} and bool(urlparse(source_link).netloc),
            "A valid original source link is required",
        )
    )
    checks.append(
        _check(
            "attribution",
            bool(attribution) and source_name.casefold() in attribution.casefold(),
            "Attribution must name the original source",
        )
    )
    checks.append(
        _check(
            "attribution_in_body",
            bool(source_name) and source_name.casefold() in body.casefold(),
            "Draft body must contain visible source attribution",
        )
    )
    checks.append(_check("category_valid", bool(category), "Category must be one of the supported editorial categories"))
    checks.append(_check("language_valid", language in {"bn", "en"}, "Language must be bn or en"))
    language_confidence = article.get("language_confidence", analysis.get("language_confidence", 1))
    try:
        language_confidence = float(language_confidence)
    except (TypeError, ValueError):
        language_confidence = 0.0
    checks.append(
        _check(
            "language_confidence",
            language_confidence >= 0.45,
            f"Language confidence is {language_confidence:.2f}",
        )
    )
    is_primary = article.get("is_primary", analysis.get("is_primary", True))
    checks.append(_check("duplicate_primary", bool(is_primary), "Only the primary item in an event cluster may be drafted for publication"))
    checks.append(_check("tags_present", 2 <= len(tags) <= 15, "Draft should have 2–15 tags"))
    checks.append(_check("image_alt_text", len(alt_text) >= 12, "Image alt text is required for accessibility"))
    checks.append(
        _check(
            "image_prompt",
            bool(image.get("featured_image_prompt") or article.get("image_prompt")),
            "Featured-image prompt is required",
        )
    )
    schema_ok = False
    schema_message = "NewsArticle JSON-LD schema is missing or invalid"
    if isinstance(schema, dict):
        try:
            json.dumps(schema)
            schema_ok = (
                schema.get("@type") in {"NewsArticle", "Article"}
                and bool(schema.get("headline"))
                and bool(schema.get("description"))
                and bool(schema.get("mainEntityOfPage"))
            )
            schema_message = "NewsArticle JSON-LD schema is present and serializable" if schema_ok else schema_message
        except (TypeError, ValueError) as exc:
            schema_message = f"Schema is not JSON serializable: {exc}"
    checks.append(_check("schema_valid", schema_ok, schema_message))
    try:
        reading_ok = float(reading_time) > 0
    except (TypeError, ValueError):
        reading_ok = False
    checks.append(_check("reading_time", reading_ok, "Reading time must be calculated"))

    source_text = " ".join(
        str(article.get(key) or "")
        for key in ("source_title", "summary", "source_summary", "content", "source_content")
    )
    if not source_text.strip():
        source_text = str(analysis.get("summary") or "")
    unsupported_quotes = [
        quote
        for quote in _quoted_strings(body)
        if normalize_title(quote) and normalize_title(quote) not in normalize_title(source_text)
    ]
    checks.append(
        _check(
            "unsupported_quotes",
            not unsupported_quotes,
            "Draft contains quoted text that is not present in the supplied source material"
            if unsupported_quotes
            else "No unsupported direct quotes detected",
        )
    )
    lowered = f"{title} {body}".casefold()
    clickbait = [phrase for phrase in CLICKBAIT_PHRASES if phrase in lowered]
    checks.append(
        _check(
            "clickbait",
            not clickbait,
            f"Clickbait phrase detected: {', '.join(clickbait)}" if clickbait else "No configured clickbait phrase detected",
        )
    )
    quality_score = analysis.get("scores", {}).get("quality") if isinstance(analysis.get("scores"), dict) else None
    if quality_score is not None:
        try:
            quality_ok = float(quality_score) >= 35
        except (TypeError, ValueError):
            quality_ok = False
        checks.append(_check("analysis_quality_score", quality_ok, f"Analyzer quality score is {quality_score}; minimum is 35"))

    failures = [check["name"] for check in checks if not check["passed"] and check["severity"] == "block"]
    warnings = [check["name"] for check in checks if not check["passed"] and check["severity"] == "warn"]
    # Length checks are warnings when usable but outside the ideal range.
    for check in checks:
        if check["name"] in {"seo_title_length", "meta_description_length"} and check["passed"]:
            length = len(title) if check["name"] == "seo_title_length" else len(meta)
            ideal = (50, 65) if check["name"] == "seo_title_length" else (140, 160)
            if not (ideal[0] <= length <= ideal[1]) and check["name"] not in warnings:
                warnings.append(check["name"])

    if failures:
        state = "quality_hold"
    elif sensitive:
        state = "editor_review"
    else:
        state = "editor_review"  # editor-first MVP: never auto-publish
    return {
        "passed": not failures,
        "state": state,
        "requires_human_review": True,
        "sensitive_review_required": sensitive,
        "review_flags": sorted(flags),
        "checks": checks,
        "failures": failures,
        "warnings": warnings,
        "checked_at": iso_utc(),
    }


def apply_quality_gate(article: dict[str, Any]) -> dict[str, Any]:
    result = evaluate_article(article)
    article["quality"] = result
    article["quality_passed"] = result["passed"]
    article["state"] = result["state"]
    article["status"] = result["state"]
    article["requires_human_review"] = True
    return article

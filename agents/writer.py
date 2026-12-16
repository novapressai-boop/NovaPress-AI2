"""SEO draft writer with a deterministic free mode and optional Gemini.

Security note: no API key is stored in this repository.  Gemini is used
only when the caller explicitly enables it, ``google-genai`` is installed,
and ``GEMINI_API_KEY`` is present in the process environment.  Every
failure in that optional path falls back to the source-grounded
deterministic draft.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Callable

import config
from agents.common import (
    atomic_write_json,
    canonical_category,
    category_slug,
    clean_html_text,
    iso_utc,
    normalize_whitespace,
    read_json,
    sha256_text,
    slugify,
    truncate_text,
    unique_preserving_order,
    word_count,
)
from agents.quality import apply_quality_gate


WRITER_VERSION = "deterministic-writer-2.0"
PROMPT_VERSION = "seo-grounded-json-v2"
INPUT_FILE = config.ANALYZED_OUTPUT_FILE
OUTPUT_FILE = config.ARTICLES_FILE
MODEL = config.GEMINI_MODEL


def _seo_title(news: dict[str, Any]) -> str:
    title = clean_html_text(news.get("title"))
    if len(title) > 65:
        title = truncate_text(title, 65, ellipsis=False)
    if len(title) < 50:
        suffix = f" | {canonical_category(news.get('category'))} News"
        if len(title) + len(suffix) <= 75:
            title = f"{title}{suffix}"
    return title


def _meta_description(news: dict[str, Any], title: str) -> str:
    summary = clean_html_text(news.get("summary") or news.get("content") or title)
    source = normalize_whitespace(news.get("source"))
    category = canonical_category(news.get("category"))
    meta = summary
    if len(meta) < 140:
        addition = f" Read this {category} update reported by {source}, with the original source linked for verification."
        meta = f"{meta.rstrip('.')}.{addition}" if meta else addition.strip()
    if len(meta) < 140:
        meta = f"{meta} NovaPress AI keeps this draft source-linked and editor-reviewed before publication."
    if len(meta) > 160:
        sentence_cut = max(meta.rfind(". ", 0, 161), meta.rfind("। ", 0, 161))
        if sentence_cut >= 100:
            meta = meta[: sentence_cut + 1]
        else:
            meta = truncate_text(meta, 160, ellipsis=False)
            meta = re.sub(r"\s+(and|or|the|a|an|to|for|with|of)$", "", meta, flags=re.I)
            if not meta.endswith("."):
                meta = meta.rstrip(" ,;:") + "."
    return meta


def _tags(news: dict[str, Any]) -> list[str]:
    values: list[str] = []
    values.extend(str(item) for item in news.get("matched_keywords") or news.get("keywords") or [])
    for entity in news.get("entities") or []:
        if isinstance(entity, dict) and entity.get("name"):
            values.append(str(entity["name"]))
    values.extend(str(item) for item in news.get("tags") or [])
    values.append(canonical_category(news.get("category")))
    if news.get("source"):
        values.append(str(news["source"]))
    cleaned = [normalize_whitespace(value) for value in values if normalize_whitespace(value)]
    return unique_preserving_order(cleaned)[:10]


def _faq(news: dict[str, Any]) -> list[dict[str, str]]:
    """Return FAQ only when the source itself answers a natural question."""

    title = clean_html_text(news.get("title"))
    summary = clean_html_text(news.get("summary"))
    if not title.endswith("?") or word_count(summary) < 12:
        return []
    return [{"question": title, "answer": truncate_text(summary, 320)}]


def _image_fields(news: dict[str, Any], title: str) -> dict[str, Any]:
    category = canonical_category(news.get("category"))
    source = normalize_whitespace(news.get("source"))
    featured = news.get("featured_image") if isinstance(news.get("featured_image"), dict) else None
    featured_url = news.get("featured_image_url") or (featured or {}).get("url")
    subject = truncate_text(title, 140)
    featured_prompt = (
        f"Editorial news illustration for a {category} story: {subject}. "
        "Symbolic, documentary-neutral composition, no identifiable real person, "
        "no invented event details, no text, no logos, 16:9 aspect ratio."
    )
    social_prompt = (
        f"Social thumbnail illustration for a {category} story: {subject}. "
        "Bold simple composition readable at small size, safe margins for headline text, "
        "no identifiable real person, no invented event details, no embedded text, 1.91:1 aspect ratio."
    )
    alt_text = f"Editorial illustration representing the {category} story: {truncate_text(title, 110)}"
    caption = (
        f"Source image provided by {source}; editor must verify rights before publication."
        if featured_url
        else "Illustrative image prompt only; any generated image must be labelled illustrative and reviewed before publication."
    )
    return {
        "featured_image_url": featured_url,
        "featured_image_prompt": featured_prompt,
        "social_thumbnail_prompt": social_prompt,
        "alt_text": alt_text,
        "caption": caption,
        "provenance": {
            "status": "source_image_available" if featured_url else "prompt_only",
            "source": source,
            "source_url": news.get("canonical_url") or news.get("link"),
            "prompt_version": PROMPT_VERSION,
            "model": None,
            "generated_at": None,
            "usage_rights": "review_required",
            "review_status": "pending",
        },
    }


def _deterministic_body(news: dict[str, Any], title: str) -> str:
    language = str(news.get("language") or "en")
    source = normalize_whitespace(news.get("source"))
    category = canonical_category(news.get("category"))
    summary = clean_html_text(news.get("summary") or news.get("content") or title)
    content = clean_html_text(news.get("content"))
    detail = content if content and content != summary else summary
    corroborating = news.get("corroborating_sources") or []
    if language == "bn":
        lines = [
            summary,
            "",
            "## সূত্র যা জানিয়েছে",
            "",
            detail,
            "",
            "## সূত্র ও যাচাই",
            "",
            f"এই খসড়াটি {source}-এর প্রকাশিত তথ্যের ওপর ভিত্তি করে তৈরি। মূল প্রতিবেদনের লিংক নিচে দেওয়া হয়েছে, যাতে সম্পাদক প্রকাশের আগে তথ্য যাচাই করতে পারেন।",
        ]
        if corroborating:
            names = ", ".join(str(item.get("source")) for item in corroborating if isinstance(item, dict) and item.get("source"))
            if names:
                lines.extend(["", f"একই ঘটনার অন্য সূত্র হিসেবে পাওয়া গেছে: {names}।"])
        lines.extend(
            [
                "",
                "## সম্পাদকীয় নোট",
                "",
                "এটি একটি উৎস-ভিত্তিক খসড়া। প্রকাশের আগে সম্পাদকের অনুমোদন প্রয়োজন এবং মূল সূত্রের বাইরে কোনো তথ্য এখানে যোগ করা হয়নি।",
            ]
        )
        return "\n".join(lines).strip()

    lines = [
        summary,
        "",
        "## What the source reports",
        "",
        detail,
        "",
        "## Source and verification",
        "",
        (
            f"This {category} draft is based on reporting by {source}. "
            "The original source is linked below so an editor can verify the details before publication."
        ),
    ]
    if corroborating:
        names = ", ".join(str(item.get("source")) for item in corroborating if isinstance(item, dict) and item.get("source"))
        if names:
            lines.extend(["", f"Corroborating coverage of the same event was also found from: {names}."])
    lines.extend(
        [
            "",
            "## Editorial note",
            "",
            "This is a source-grounded draft. It requires editor approval before publication, and no facts beyond the linked source material have been added.",
        ]
    )
    return "\n".join(lines).strip()


def build_prompt(news: dict[str, Any]) -> str:
    """Build the optional Gemini prompt from source material only."""

    return f"""
You are the SEO news writer for NovaPress AI.

Write only from the supplied source material. Do not invent facts, quotes,
statistics, background, motives, or events. Preserve uncertainty and source
attribution. Write in the source language ({news.get('language') or 'en'}).
Keep the article length proportional to the available source material; do
not pad a short summary into a long article.

Category: {canonical_category(news.get('category'))}
Source: {news.get('source') or ''}
Original title: {news.get('title') or ''}
Summary: {news.get('summary') or ''}
Content: {news.get('content') or ''}
Corroborating sources: {json.dumps(news.get('corroborating_sources') or [], ensure_ascii=False)}

Return JSON only with exactly these fields:
{{"title": string, "meta_description": string, "article": string,
  "tags": [string], "image_prompt": string}}
The meta description should normally be 140-160 characters. The image
prompt must be symbolic/editorial and must not depict an identifiable real
person as participating in an unverified event.
""".strip()


def parse_gemini_response(text: Any) -> dict[str, Any] | None:
    if not text:
        return None
    value = str(text).strip()
    value = re.sub(r"^```(?:json)?\s*", "", value, flags=re.I)
    value = re.sub(r"\s*```$", "", value)
    try:
        data = json.loads(value)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", value, flags=re.S)
        if not match:
            return None
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
    if not isinstance(data, dict):
        return None
    required = ("title", "meta_description", "article", "tags", "image_prompt")
    if any(field not in data for field in required):
        return None
    if not all(isinstance(data[field], str) and data[field].strip() for field in required if field != "tags"):
        return None
    if not isinstance(data["tags"], list) or not all(isinstance(tag, str) for tag in data["tags"]):
        return None
    return data


def generate_with_gemini(
    news: dict[str, Any],
    *,
    api_key: str | None = None,
    model: str | None = None,
    client_factory: Callable[[str], Any] | None = None,
) -> dict[str, Any] | None:
    """Try optional Gemini drafting; return None for any unavailable path."""

    key = api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")
    if not key:
        return None
    try:
        if client_factory is not None:
            client = client_factory(key)
            types = None
        else:
            from google import genai  # type: ignore
            from google.genai import types as genai_types  # type: ignore

            client = genai.Client(api_key=key)
            types = genai_types
        kwargs: dict[str, Any] = {
            "model": model or os.environ.get("GEMINI_MODEL") or MODEL,
            "contents": build_prompt(news),
        }
        if types is not None:
            kwargs["config"] = types.GenerateContentConfig(response_mime_type="application/json")
        response = client.models.generate_content(**kwargs)
        return parse_gemini_response(getattr(response, "text", ""))
    except Exception:
        return None


def _schema(news: dict[str, Any], *, title: str, meta: str, slug: str, tags: list[str], image: dict[str, Any]) -> dict[str, Any]:
    canonical_path = f"/articles/{slug}"
    main_entity = f"{config.SITE_BASE_URL}{canonical_path}" if config.SITE_BASE_URL else canonical_path
    schema: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "NewsArticle",
        "headline": title,
        "description": meta,
        "mainEntityOfPage": {"@type": "WebPage", "@id": main_entity},
        "author": {"@type": "Organization", "name": config.SITE_NAME},
        "publisher": {"@type": "Organization", "name": config.SITE_NAME},
        "articleSection": canonical_category(news.get("category")),
        "keywords": ", ".join(tags),
        "inLanguage": news.get("language") or "en",
        "isBasedOn": news.get("canonical_url") or news.get("link"),
    }
    if news.get("published_at"):
        schema["datePublished"] = news["published_at"]
    schema["dateModified"] = iso_utc()
    if image.get("featured_image_url"):
        schema["image"] = [image["featured_image_url"]]
    return schema


def build_article(news: dict[str, Any], *, use_gemini: bool = False) -> dict[str, Any]:
    """Build one complete, quality-gated draft from an analyzed article."""

    generated = generate_with_gemini(news) if use_gemini else None
    mode = "gemini" if generated else "deterministic"
    title = clean_html_text(generated.get("title")) if generated else _seo_title(news)
    if len(title) > 75:
        title = truncate_text(title, 75, ellipsis=False)
    meta = clean_html_text(generated.get("meta_description")) if generated else _meta_description(news, title)
    if len(meta) < 70 or len(meta) > 180:
        meta = _meta_description(news, title)
    body = str(generated.get("article") or "").strip() if generated else _deterministic_body(news, title)
    source_name = normalize_whitespace(news.get("source"))
    if source_name and source_name.casefold() not in body.casefold():
        body = f"{body}\n\n## Source\n\nSource: {source_name}. Original report: {news.get('canonical_url') or news.get('link') or ''}".strip()
    tags = unique_preserving_order([normalize_whitespace(tag) for tag in (generated.get("tags") if generated else _tags(news)) if normalize_whitespace(tag)])[:10]
    if len(tags) < 2:
        tags = _tags(news)
    slug_base = slugify(news.get("title") or title, fallback="")
    if not slug_base:
        slug_base = f"{category_slug(news.get('category'))}-{sha256_text(news.get('id') or title)[:8]}"
    slug = slug_base[:90].strip("-")
    image = _image_fields(news, title)
    if generated and generated.get("image_prompt"):
        image["featured_image_prompt"] = clean_html_text(generated["image_prompt"])
    faq = _faq(news)
    reading_time = max(1, round(word_count(body) / 200))
    internal_links = [
        {"label": canonical_category(news.get("category")), "url": f"/category/{category_slug(news.get('category'))}"}
    ]
    internal_links.extend(
        {"label": tag, "url": f"/topic/{slugify(tag, fallback='topic')}"}
        for tag in tags[:3]
        if slugify(tag, fallback="")
    )
    external_references = [
        {
            "source": source_name,
            "title": clean_html_text(news.get("title")),
            "url": news.get("canonical_url") or news.get("link"),
        }
    ]
    for item in news.get("corroborating_sources") or []:
        if isinstance(item, dict) and item.get("link"):
            external_references.append(
                {"source": item.get("source"), "title": item.get("title"), "url": item.get("link")}
            )
    schema = _schema(news, title=title, meta=meta, slug=slug, tags=tags, image=image)
    attribution = normalize_whitespace(news.get("attribution") or f"Source: {source_name}")
    article: dict[str, Any] = {
        "id": str(news.get("id") or sha256_text(title, news.get("link"))[:32]),
        "source_article_id": news.get("id"),
        "event_cluster_id": news.get("event_cluster_id"),
        "is_primary": bool(news.get("is_primary", True)),
        "corroborating_sources": news.get("corroborating_sources") or [],
        "title": title,
        "seo_title": title,
        "source_title": clean_html_text(news.get("title")),
        "meta_description": meta,
        "slug": slug,
        "article": body,
        "body": body,
        "summary": clean_html_text(news.get("summary")),
        "source_summary": clean_html_text(news.get("summary")),
        "source_content": clean_html_text(news.get("content")),
        "content": clean_html_text(news.get("content")),
        "category": canonical_category(news.get("category")),
        "language": news.get("language") or "en",
        "language_confidence": news.get("language_confidence", 0.5),
        "tags": tags,
        "faq": faq,
        "reading_time_minutes": reading_time,
        "internal_links": internal_links,
        "external_references": external_references,
        "schema": schema,
        "seo": {
            "title": title,
            "meta_description": meta,
            "slug": slug,
            "tags": tags,
            "faq": faq,
            "reading_time_minutes": reading_time,
            "internal_links": internal_links,
            "external_references": external_references,
            "schema": schema,
        },
        "image": image,
        "image_prompt": image["featured_image_prompt"],
        "social_thumbnail_prompt": image["social_thumbnail_prompt"],
        "image_alt": image["alt_text"],
        "image_caption": image["caption"],
        "featured_image_url": image["featured_image_url"],
        "source": source_name,
        "source_id": news.get("source_id"),
        "attribution": attribution,
        "link": news.get("canonical_url") or news.get("link"),
        "canonical_url": news.get("canonical_url") or news.get("link"),
        "original_link": news.get("original_link") or news.get("link"),
        "published": news.get("published"),
        "published_at": news.get("published_at"),
        "priority": news.get("priority"),
        "score": news.get("total_score", 0),
        "scores": news.get("scores") or (news.get("analysis") or {}).get("scores") or {},
        "analysis": news.get("analysis") or {},
        "review_flags": news.get("review_flags") or [],
        "requires_human_review": True,
        "created_by": config.SITE_NAME,
        "created_at": iso_utc(),
        "writer_mode": mode,
        "writer_version": WRITER_VERSION,
        "model_version": (os.environ.get("GEMINI_MODEL") or MODEL) if generated else WRITER_VERSION,
        "prompt_version": PROMPT_VERSION,
        "state": "drafted",
        "status": "drafted",
        "editorial": {"decision": None, "reason": "", "actor": None, "decided_at": None},
        "corrections": [],
    }
    return apply_quality_gate(article)


def generate_article(news: dict[str, Any], *, use_gemini: bool = False) -> dict[str, Any]:
    """Legacy-compatible helper returning the core generated fields."""

    article = build_article(news, use_gemini=use_gemini)
    return {
        "title": article["title"],
        "meta_description": article["meta_description"],
        "article": article["article"],
        "tags": article["tags"],
        "image_prompt": article["image_prompt"],
    }


def validate_article(article: Any) -> bool:
    if not isinstance(article, dict):
        return False
    required = ("title", "meta_description", "article", "tags", "image_prompt")
    if any(not article.get(field) for field in required):
        return False
    return isinstance(article["tags"], list) and 2 <= len(article["tags"]) <= 15


def load_news(input_file: str | Path | None = None) -> list[dict[str, Any]]:
    data = read_json(Path(input_file or INPUT_FILE), default=[])
    if not isinstance(data, list):
        return []
    eligible: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        if "draft_eligible" in item:
            allowed = bool(item["draft_eligible"])
        elif "approved" in item:
            allowed = bool(item["approved"])
        else:
            allowed = bool(item.get("is_primary", True))
        if allowed and item.get("is_primary", True):
            eligible.append(item)
    return eligible


def save_articles(articles: list[dict[str, Any]], output_file: str | Path | None = None) -> Path:
    return atomic_write_json(Path(output_file or OUTPUT_FILE), articles)


def process_articles(
    articles: list[dict[str, Any]] | None = None,
    *,
    input_file: str | Path | None = None,
    output_file: str | Path | None = None,
    limit: int | None = None,
    use_gemini: bool = False,
    write_output: bool = True,
) -> list[dict[str, Any]]:
    source_articles = articles if articles is not None else load_news(input_file)
    if limit is not None:
        source_articles = source_articles[: max(0, int(limit))]
    drafts: list[dict[str, Any]] = []
    used_slugs: set[str] = set()
    for news in source_articles:
        if not isinstance(news, dict) or not news.get("is_primary", True):
            continue
        if "draft_eligible" in news and not news["draft_eligible"]:
            continue
        draft = build_article(news, use_gemini=use_gemini)
        if draft["slug"] in used_slugs:
            draft["slug"] = f"{draft['slug']}-{sha256_text(draft['id'])[:6]}"
            draft["seo"]["slug"] = draft["slug"]
            draft["schema"] = _schema(
                news,
                title=draft["title"],
                meta=draft["meta_description"],
                slug=draft["slug"],
                tags=draft["tags"],
                image=draft["image"],
            )
            draft["seo"]["schema"] = draft["schema"]
            apply_quality_gate(draft)
        used_slugs.add(draft["slug"])
        drafts.append(draft)
    if write_output:
        save_articles(drafts, output_file)
    return drafts


def main(*, use_gemini: bool = False) -> list[dict[str, Any]]:
    articles = process_articles(use_gemini=use_gemini)
    print(f"Created {len(articles)} editor-review drafts.")
    return articles


if __name__ == "__main__":
    main()

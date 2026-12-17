"""Source registry, feed health, and normalized news collection.

Free/default mode uses only the standard library.  If ``feedparser`` and/or
``requests`` are installed they are used opportunistically, but neither is
required for the offline demo or the test suite.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlparse

import config
from agents.common import (
    atomic_write_json,
    canonical_category,
    canonicalize_url,
    clean_html_text,
    detect_language,
    iso_utc,
    normalize_title,
    normalize_whitespace,
    parse_datetime,
    read_json,
    sha256_text,
    slugify,
    unique_preserving_order,
    url_domain,
    utc_now,
)


@dataclass
class FetchResult:
    status_code: int
    content: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    final_url: str = ""
    latency_ms: int = 0


Fetcher = Callable[[str, dict[str, str], float, int], FetchResult]


def _default_fetcher(url: str, headers: dict[str, str], timeout: float, max_bytes: int) -> FetchResult:
    """Fetch a feed with requests when available, otherwise urllib."""

    started = time.monotonic()
    try:
        import requests  # type: ignore

        response = requests.get(url, headers=headers, timeout=timeout, stream=True)
        try:
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"Feed response exceeded {max_bytes} bytes")
                chunks.append(chunk)
            return FetchResult(
                status_code=int(response.status_code),
                content=b"".join(chunks),
                headers={str(k).lower(): str(v) for k, v in response.headers.items()},
                final_url=str(response.url),
                latency_ms=int((time.monotonic() - started) * 1000),
            )
        finally:
            response.close()
    except ImportError:
        pass

    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            content = response.read(max_bytes + 1)
            if len(content) > max_bytes:
                raise ValueError(f"Feed response exceeded {max_bytes} bytes")
            return FetchResult(
                status_code=int(getattr(response, "status", 200)),
                content=content,
                headers={str(k).lower(): str(v) for k, v in response.headers.items()},
                final_url=response.geturl(),
                latency_ms=int((time.monotonic() - started) * 1000),
            )
    except urllib.error.HTTPError as exc:
        return FetchResult(
            status_code=int(exc.code),
            content=exc.read(max_bytes + 1) if hasattr(exc, "read") else b"",
            headers={str(k).lower(): str(v) for k, v in (exc.headers or {}).items()},
            final_url=exc.geturl() if hasattr(exc, "geturl") else url,
            latency_ms=int((time.monotonic() - started) * 1000),
        )


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].casefold()


def _children(element: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in list(element) if _local_name(child.tag) == name.casefold()]


def _first_text(element: ET.Element, names: tuple[str, ...]) -> str:
    for name in names:
        for child in _children(element, name):
            text = "".join(child.itertext()).strip()
            if text:
                return text
    return ""


def _parse_feed_stdlib(content: bytes) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    root = ET.fromstring(content)
    root_name = _local_name(root.tag)
    channel = root
    if root_name == "rss":
        channels = _children(root, "channel")
        if channels:
            channel = channels[0]
    feed_meta = {
        "title": _first_text(channel, ("title",)),
        "link": _first_text(channel, ("link",)),
        "language": _first_text(channel, ("language",)),
    }
    item_elements: list[ET.Element] = []
    for element in root.iter():
        if _local_name(element.tag) in {"item", "entry"}:
            item_elements.append(element)

    entries: list[dict[str, Any]] = []
    for item in item_elements:
        links: list[dict[str, str]] = []
        enclosures: list[dict[str, str]] = []
        media: list[dict[str, str]] = []
        thumbnails: list[dict[str, str]] = []
        tags: list[str] = []
        authors: list[str] = []
        for child in list(item):
            name = _local_name(child.tag)
            attrs = {str(k).casefold(): str(v) for k, v in child.attrib.items()}
            text = "".join(child.itertext()).strip()
            if name == "link":
                href = attrs.get("href") or text
                rel = attrs.get("rel", "alternate")
                if href:
                    links.append({"href": href, "rel": rel, "type": attrs.get("type", "")})
                    if rel == "enclosure":
                        enclosures.append({"url": href, "type": attrs.get("type", ""), "length": attrs.get("length", "")})
            elif name == "enclosure" and attrs.get("url"):
                enclosures.append({"url": attrs["url"], "type": attrs.get("type", ""), "length": attrs.get("length", "")})
            elif name in {"content", "thumbnail"} and attrs.get("url"):
                record = {
                    "url": attrs["url"],
                    "type": attrs.get("type", ""),
                    "medium": attrs.get("medium", ""),
                    "width": attrs.get("width", ""),
                    "height": attrs.get("height", ""),
                }
                (thumbnails if name == "thumbnail" else media).append(record)
            elif name == "category":
                value = attrs.get("term") or text
                if value:
                    tags.append(value)
            elif name in {"author", "creator"}:
                # Atom author contains a nested name element.
                nested = _first_text(child, ("name",))
                value = nested or text
                if value:
                    authors.append(value)
        alternate = next((link["href"] for link in links if link.get("rel") in {"", "alternate"}), "")
        if not alternate and links:
            alternate = links[0]["href"]
        entries.append(
            {
                "title": _first_text(item, ("title",)),
                "link": alternate,
                "summary": _first_text(item, ("summary", "description")),
                "content": _first_text(item, ("encoded", "content")),
                "published": _first_text(item, ("pubdate", "published", "date")),
                "updated": _first_text(item, ("updated",)),
                "guid": _first_text(item, ("guid", "id")),
                "authors": unique_preserving_order(authors),
                "tags": unique_preserving_order(tags),
                "media_content": media,
                "media_thumbnail": thumbnails,
                "enclosures": enclosures,
                "links": links,
            }
        )
    return feed_meta, entries


def _parse_feed_feedparser(content: bytes) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    try:
        import feedparser  # type: ignore
    except ImportError:
        return None
    parsed = feedparser.parse(content)
    if getattr(parsed, "bozo", False) and not getattr(parsed, "entries", None):
        raise ValueError(f"Feed parse error: {getattr(parsed, 'bozo_exception', 'unknown')}")
    feed = getattr(parsed, "feed", {}) or {}
    entries: list[dict[str, Any]] = []
    for entry in getattr(parsed, "entries", []) or []:
        content_values = entry.get("content") or []
        content_text = ""
        if content_values and isinstance(content_values[0], dict):
            content_text = str(content_values[0].get("value") or "")
        authors = []
        for author in entry.get("authors") or []:
            if isinstance(author, dict) and author.get("name"):
                authors.append(str(author["name"]))
        if entry.get("author"):
            authors.append(str(entry["author"]))
        tags = []
        for tag in entry.get("tags") or []:
            if isinstance(tag, dict) and tag.get("term"):
                tags.append(str(tag["term"]))
        entries.append(
            {
                "title": str(entry.get("title") or ""),
                "link": str(entry.get("link") or ""),
                "summary": str(entry.get("summary") or entry.get("description") or ""),
                "content": content_text,
                "published": str(entry.get("published") or entry.get("updated") or ""),
                "published_parsed": entry.get("published_parsed") or entry.get("updated_parsed"),
                "updated": str(entry.get("updated") or ""),
                "guid": str(entry.get("id") or entry.get("guid") or ""),
                "authors": unique_preserving_order(authors),
                "tags": unique_preserving_order(tags),
                "media_content": list(entry.get("media_content") or []),
                "media_thumbnail": list(entry.get("media_thumbnail") or []),
                "enclosures": list(entry.get("enclosures") or []),
                "links": list(entry.get("links") or []),
            }
        )
    return (
        {
            "title": str(feed.get("title") or ""),
            "link": str(feed.get("link") or ""),
            "language": str(feed.get("language") or ""),
        },
        entries,
    )


def parse_feed_content(content: bytes) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Parse RSS/Atom bytes.  feedparser is preferred when installed."""

    parsed = _parse_feed_feedparser(content)
    if parsed is not None:
        return parsed
    return _parse_feed_stdlib(content)


def validate_source(raw: Any, *, source_file: str = "", index: int = 0) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []

    def fail(field_name: str, message: str) -> None:
        errors.append({"file": source_file, "index": index, "field": field_name, "error": message})

    if not isinstance(raw, dict):
        fail("source", "Source entry must be a JSON object")
        return None, errors
    name = normalize_whitespace(raw.get("name"))
    feed_url = normalize_whitespace(raw.get("feed_url") or raw.get("rss") or raw.get("url"))
    if not name:
        fail("name", "Source name is required")
    parsed_url = urlparse(feed_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        fail("feed_url", "A valid http(s) RSS/Atom URL is required")
    category = canonical_category(raw.get("category"), default="")
    if not category:
        fail("category", "A supported category is required")
    language = normalize_whitespace(raw.get("language") or "en").casefold().split("-")[0]
    if language not in {"bn", "en"}:
        fail("language", "Language must be bn or en for this MVP")
    try:
        trust_tier = int(raw.get("trust_tier", 2))
    except (TypeError, ValueError):
        trust_tier = 0
    if trust_tier not in {1, 2, 3}:
        fail("trust_tier", "Trust tier must be 1, 2, or 3")
    status = normalize_whitespace(raw.get("status") or "active").casefold()
    if status not in {"active", "degraded", "broken", "paused", "retired"}:
        fail("status", "Unsupported source status")
    if errors:
        return None, errors

    domain = normalize_whitespace(raw.get("domain")).casefold().removeprefix("www.") or url_domain(feed_url)
    source_id = slugify(raw.get("source_id") or raw.get("id") or name, fallback="source")
    categories = raw.get("categories") if isinstance(raw.get("categories"), list) else [category]
    categories = unique_preserving_order([canonical_category(item, default=category) for item in categories])
    attribution = normalize_whitespace(raw.get("attribution_template") or raw.get("attribution") or f"Source: {name}")
    return (
        {
            "source_id": source_id,
            "name": name,
            "domain": domain,
            "feed_url": feed_url,
            "rss": feed_url,  # legacy compatibility
            "canonical_feed_url": canonicalize_url(feed_url),
            "category": category,
            "categories": categories,
            "language": language,
            "country_scope": normalize_whitespace(raw.get("country_scope") or ("Bangladesh" if category == "Bangladesh" else "international")),
            "trust_tier": trust_tier,
            "status": status,
            "enabled": bool(raw.get("enabled", status not in {"paused", "retired"})),
            "attribution_template": attribution,
            "parser_type": normalize_whitespace(raw.get("parser_type") or "rss_atom"),
            "update_frequency_minutes": raw.get("update_frequency_minutes"),
            "registry_file": source_file,
        },
        [],
    )


def load_source_registry(sources_dir: str | Path | None = None) -> dict[str, Any]:
    """Load and validate all source JSON files without crashing on one bad file."""

    directory = Path(sources_dir or config.SOURCE_DIR)
    sources: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    if not directory.exists():
        return {
            "sources": [],
            "errors": [{"file": str(directory), "index": None, "field": "sources_dir", "error": "Sources folder not found"}],
            "duplicates": [],
        }
    seen_feed_urls: dict[str, dict[str, Any]] = {}
    seen_names: dict[str, dict[str, Any]] = {}
    used_ids: set[str] = set()
    for path in sorted(directory.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append({"file": path.name, "index": None, "field": "json", "error": str(exc)})
            continue
        if isinstance(data, dict) and not data:
            entries: list[Any] = []
        elif isinstance(data, dict) and isinstance(data.get("sources"), list):
            entries = data["sources"]
        elif isinstance(data, list):
            entries = data
        else:
            errors.append({"file": path.name, "index": None, "field": "root", "error": "Expected a JSON list of sources"})
            continue
        for index, raw in enumerate(entries):
            source, source_errors = validate_source(raw, source_file=path.name, index=index)
            errors.extend(source_errors)
            if source is None:
                continue
            duplicate_of = seen_feed_urls.get(source["canonical_feed_url"])
            name_key = f"{normalize_title(source['name'])}|{source['domain']}"
            if duplicate_of is None:
                duplicate_of = seen_names.get(name_key)
            if duplicate_of is not None:
                duplicates.append(
                    {
                        "source_id": source["source_id"],
                        "name": source["name"],
                        "feed_url": source["feed_url"],
                        "duplicate_of": duplicate_of["source_id"],
                        "status": "duplicate_alias",
                    }
                )
                continue
            if source["source_id"] in used_ids:
                source["source_id"] = f"{source['source_id']}-{sha256_text(source['canonical_feed_url'])[:6]}"
            used_ids.add(source["source_id"])
            seen_feed_urls[source["canonical_feed_url"]] = source
            seen_names[name_key] = source
            sources.append(source)
    return {"sources": sources, "errors": errors, "duplicates": duplicates}


def _image_candidate_score(candidate: dict[str, Any]) -> int:
    try:
        width = int(float(candidate.get("width") or 0))
    except (TypeError, ValueError):
        width = 0
    try:
        height = int(float(candidate.get("height") or 0))
    except (TypeError, ValueError):
        height = 0
    return width * height


def extract_featured_image(entry: dict[str, Any], *, base_url: str = "") -> dict[str, Any] | None:
    candidates: list[dict[str, Any]] = []
    for key in ("media_content", "media_thumbnail", "enclosures"):
        for item in entry.get(key) or []:
            if not isinstance(item, dict):
                continue
            url = normalize_whitespace(item.get("url") or item.get("href"))
            media_type = normalize_whitespace(item.get("type")).casefold()
            medium = normalize_whitespace(item.get("medium")).casefold()
            if not url:
                continue
            if key == "enclosures" and media_type and not media_type.startswith("image/"):
                continue
            if medium and medium != "image" and media_type and not media_type.startswith("image/"):
                continue
            candidates.append({**item, "url": url, "origin": key})
    if not candidates:
        html_blob = " ".join(str(entry.get(key) or "") for key in ("content", "summary"))
        match = re.search(r"<img[^>]+(?:src|data-src)=[\"']([^\"']+)[\"']", html_blob, flags=re.I)
        if match:
            alt_match = re.search(r"<img[^>]+alt=[\"']([^\"']*)[\"']", html_blob, flags=re.I)
            candidates.append({"url": match.group(1), "alt": alt_match.group(1) if alt_match else "", "origin": "html_img"})
    valid: list[dict[str, Any]] = []
    for candidate in candidates:
        absolute = urljoin(base_url, str(candidate["url"]))
        if urlparse(absolute).scheme not in {"http", "https"}:
            continue
        if _image_candidate_score(candidate) == 1:
            continue
        valid.append({**candidate, "url": absolute})
    if not valid:
        return None
    valid.sort(key=_image_candidate_score, reverse=True)
    chosen = valid[0]
    return {
        "url": chosen["url"],
        "alt": clean_html_text(chosen.get("alt") or chosen.get("title") or ""),
        "width": chosen.get("width") or None,
        "height": chosen.get("height") or None,
        "origin": chosen.get("origin") or "feed",
        "rights_status": "source_provided_review_required",
    }


def normalize_entry(entry: dict[str, Any], source: dict[str, Any], *, collected_at: str | None = None) -> dict[str, Any] | None:
    title = clean_html_text(entry.get("title"), max_chars=500)
    original_link = normalize_whitespace(entry.get("link"))
    if not title or not original_link:
        return None
    canonical_url = canonicalize_url(urljoin(source["feed_url"], original_link))
    summary = clean_html_text(entry.get("summary"), max_chars=2000)
    content = clean_html_text(entry.get("content"), max_chars=20000)
    if not summary and content:
        summary = clean_html_text(content, max_chars=2000)
    published_raw = normalize_whitespace(entry.get("published") or entry.get("updated"))
    published_dt = parse_datetime(entry.get("published_parsed") or published_raw)
    detected_language, language_confidence = detect_language(f"{title} {summary}", fallback=source["language"])
    language = detected_language if language_confidence >= 0.55 else source["language"]
    if language_confidence == 0:
        language_confidence = 0.5
    featured_image = extract_featured_image(entry, base_url=canonical_url)
    guid = normalize_whitespace(entry.get("guid"))
    fingerprint = sha256_text("v1", canonical_url, normalize_title(title), normalize_title(summary))
    story_fingerprint = sha256_text("story-v1", normalize_title(title))
    article_id = sha256_text("article-v1", source["source_id"], guid or canonical_url, normalize_title(title))[:32]
    completeness_fields = [title, canonical_url, summary, published_dt, source.get("name"), featured_image, entry.get("authors")]
    completeness = round(sum(1 for value in completeness_fields if value) / len(completeness_fields), 3)
    return {
        "id": article_id,
        "source_id": source["source_id"],
        "source": source["name"],
        "source_domain": source["domain"],
        "trust_tier": source["trust_tier"],
        "attribution": source["attribution_template"].replace("{name}", source["name"]),
        "category": source["category"],
        "source_category": source["category"],
        "language": language,
        "language_confidence": language_confidence,
        "title": title,
        "normalized_title": normalize_title(title),
        "link": canonical_url,
        "canonical_url": canonical_url,
        "original_link": original_link,
        "guid": guid,
        "summary": summary,
        "content": content,
        "authors": unique_preserving_order([clean_html_text(item) for item in entry.get("authors") or [] if clean_html_text(item)]),
        "tags": unique_preserving_order([clean_html_text(item) for item in entry.get("tags") or [] if clean_html_text(item)]),
        "featured_image": featured_image,
        "featured_image_url": featured_image["url"] if featured_image else None,
        "published": published_raw,
        "published_at": iso_utc(published_dt) if published_dt else None,
        "collected_at": collected_at or iso_utc(),
        "fingerprint": fingerprint,
        "story_fingerprint": story_fingerprint,
        "completeness_score": completeness,
        "state": "discovered",
        "status": "discovered",
    }


class NewsCollector:
    def __init__(
        self,
        sources_dir: str | Path | None = None,
        output_file: str | Path | None = None,
        *,
        health_file: str | Path | None = None,
        raw_file: str | Path | None = None,
        max_per_source: int | None = None,
        max_raw_entries: int | None = None,
        timeout: float | None = None,
        max_bytes: int | None = None,
        fetcher: Fetcher | None = None,
    ) -> None:
        self.sources_dir = Path(sources_dir or config.SOURCE_DIR)
        self.output_file = Path(output_file or config.NEWS_OUTPUT_FILE)
        self.output_dir = self.output_file.parent
        self.health_file = Path(health_file or self.output_dir / "source_health.json")
        self.raw_file = Path(raw_file or self.output_dir / "raw_items.json")
        self.max_per_source = int(max_per_source if max_per_source is not None else config.MAX_NEWS_PER_SOURCE)
        self.max_raw_entries = int(max_raw_entries if max_raw_entries is not None else config.MAX_RAW_ENTRIES_PER_SOURCE)
        self.timeout = float(timeout if timeout is not None else config.FEED_TIMEOUT_SECONDS)
        self.max_bytes = int(max_bytes if max_bytes is not None else config.FEED_MAX_BYTES)
        self.fetcher = fetcher or _default_fetcher
        self.news: list[dict[str, Any]] = []
        self.raw_items: list[dict[str, Any]] = []
        self.health: list[dict[str, Any]] = []
        self.registry: dict[str, Any] = {"sources": [], "errors": [], "duplicates": []}

    # Legacy helper kept for compatibility.
    def make_id(self, text: str) -> str:
        return sha256_text(text)[:32]

    def load_sources(self) -> list[dict[str, Any]]:
        self.registry = load_source_registry(self.sources_dir)
        return list(self.registry["sources"])

    def _previous_health(self) -> dict[str, dict[str, Any]]:
        data = read_json(self.health_file, default=[])
        records = data.get("sources", []) if isinstance(data, dict) else data
        if not isinstance(records, list):
            return {}
        return {str(item.get("source_id")): item for item in records if isinstance(item, dict) and item.get("source_id")}

    def collect_news(self, *, save: bool = True) -> list[dict[str, Any]]:
        sources = self.load_sources()
        previous = self._previous_health()
        collected: list[dict[str, Any]] = []
        raw_items: list[dict[str, Any]] = []
        health: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        successful_sources = 0

        for duplicate in self.registry.get("duplicates", []):
            health.append({**duplicate, "last_checked_at": iso_utc(), "entries_seen": 0, "entries_kept": 0})

        for source in sources:
            prior = previous.get(source["source_id"], {})
            record: dict[str, Any] = {
                "source_id": source["source_id"],
                "name": source["name"],
                "feed_url": source["feed_url"],
                "category": source["category"],
                "trust_tier": source["trust_tier"],
                "status": source["status"],
                "last_checked_at": iso_utc(),
                "last_success_at": prior.get("last_success_at"),
                "consecutive_failures": int(prior.get("consecutive_failures") or 0),
                "http_status": None,
                "latency_ms": None,
                "entries_seen": 0,
                "entries_kept": 0,
                "error": None,
                "etag": prior.get("etag"),
                "last_modified": prior.get("last_modified"),
            }
            if not source.get("enabled", True):
                record["status"] = source["status"] if source["status"] in {"paused", "retired"} else "paused"
                health.append(record)
                continue
            headers = {
                "User-Agent": config.USER_AGENT,
                "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.5",
            }
            if prior.get("etag"):
                headers["If-None-Match"] = str(prior["etag"])
            if prior.get("last_modified"):
                headers["If-Modified-Since"] = str(prior["last_modified"])
            try:
                result = self.fetcher(source["feed_url"], headers, self.timeout, self.max_bytes)
                record["http_status"] = result.status_code
                record["latency_ms"] = result.latency_ms
                record["final_url"] = result.final_url or source["feed_url"]
                if result.headers.get("etag"):
                    record["etag"] = result.headers["etag"]
                if result.headers.get("last-modified"):
                    record["last_modified"] = result.headers["last-modified"]
                if result.status_code == 304:
                    record["status"] = "active"
                    record["consecutive_failures"] = 0
                    record["last_success_at"] = iso_utc()
                    successful_sources += 1
                    health.append(record)
                    continue
                if result.status_code < 200 or result.status_code >= 300:
                    raise RuntimeError(f"HTTP {result.status_code} while fetching feed")
                if not result.content:
                    raise ValueError("Feed response was empty")
                feed_meta, entries = parse_feed_content(result.content)
                record["feed_title"] = feed_meta.get("title") or ""
                record["entries_seen"] = len(entries)
                normalized: list[dict[str, Any]] = []
                for entry in entries[: self.max_raw_entries]:
                    raw_items.append(
                        {
                            "source_id": source["source_id"],
                            "source": source["name"],
                            "feed_url": source["feed_url"],
                            "fetched_at": record["last_checked_at"],
                            "entry": {
                                key: value
                                for key, value in entry.items()
                                if key != "published_parsed" and isinstance(value, (str, int, float, bool, list, dict, type(None)))
                            },
                        }
                    )
                    article = normalize_entry(entry, source, collected_at=record["last_checked_at"])
                    if article:
                        normalized.append(article)
                normalized.sort(key=lambda item: item.get("published_at") or "", reverse=True)
                kept = 0
                for article in normalized:
                    if kept >= self.max_per_source:
                        break
                    dedupe_keys = {
                        f"url:{article['canonical_url']}",
                        f"fingerprint:{article['fingerprint']}",
                    }
                    if article.get("guid"):
                        dedupe_keys.add(f"guid:{source['source_id']}:{article['guid']}")
                    if dedupe_keys & seen_keys:
                        continue
                    seen_keys.update(dedupe_keys)
                    collected.append(article)
                    kept += 1
                record["entries_kept"] = kept
                record["status"] = "active" if entries else "degraded"
                record["consecutive_failures"] = 0
                record["last_success_at"] = iso_utc()
                successful_sources += 1
            except Exception as exc:  # one broken feed must not stop the run
                failures = int(prior.get("consecutive_failures") or 0) + 1
                record["consecutive_failures"] = failures
                record["error"] = f"{type(exc).__name__}: {exc}"
                last_success = parse_datetime(prior.get("last_success_at"))
                stale = bool(last_success and utc_now() - last_success > timedelta(hours=24))
                record["status"] = (
                    "broken"
                    if failures >= config.FEED_BROKEN_FAILURE_THRESHOLD or stale
                    else "degraded"
                )
            health.append(record)

        collected.sort(key=lambda item: item.get("published_at") or "", reverse=True)
        self.news = collected
        self.raw_items = raw_items
        self.health = health
        if save:
            self.save_news(successful_sources=successful_sources)
        return list(collected)

    def save_news(self, *, successful_sources: int | None = None) -> None:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        existing = read_json(self.output_file, default=[])
        preserve_existing = (
            not self.news
            and successful_sources == 0
            and isinstance(existing, list)
            and bool(existing)
        )
        if not preserve_existing:
            atomic_write_json(self.output_file, self.news)
            atomic_write_json(self.raw_file, self.raw_items)
        atomic_write_json(
            self.health_file,
            {
                "generated_at": iso_utc(),
                "registry_errors": self.registry.get("errors", []),
                "duplicates": self.registry.get("duplicates", []),
                "sources": self.health,
            },
        )


def collect_news(**kwargs: Any) -> list[dict[str, Any]]:
    """Collect normalized articles and return them (fixes news_hunter)."""

    return NewsCollector(**kwargs).collect_news()


if __name__ == "__main__":
    articles = collect_news()
    print(f"Collected {len(articles)} normalized articles.")

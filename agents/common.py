"""Shared, dependency-light helpers for the NovaPress AI MVP.

The free/default pipeline intentionally relies on the Python standard
library wherever practical.  Optional packages can improve feed parsing or
LLM drafting, but importing this module must never require a network
connection, an API key, or a paid service.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import unicodedata
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse


CATEGORIES = (
    "Bangladesh",
    "International",
    "Sports",
    "Technology",
    "Women's Lifestyle",
)

_CATEGORY_ALIASES = {
    "bangladesh": "Bangladesh",
    "international": "International",
    "world": "International",
    "sports": "Sports",
    "sport": "Sports",
    "technology": "Technology",
    "tech": "Technology",
    "women": "Women's Lifestyle",
    "woman": "Women's Lifestyle",
    "women's lifestyle": "Women's Lifestyle",
    "womens lifestyle": "Women's Lifestyle",
    "women lifestyle": "Women's Lifestyle",
    "beauty": "Women's Lifestyle",
    "health": "Women's Lifestyle",
    "lifestyle": "Women's Lifestyle",
    "general": "International",
}

_TRACKING_QUERY_KEYS = {
    "fbclid",
    "gclid",
    "dclid",
    "msclkid",
    "mc_cid",
    "mc_eid",
    "igshid",
    "ref_src",
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(value: datetime | None = None) -> str:
    """Return an ISO-8601 UTC timestamp with a ``Z`` suffix."""

    moment = value or utc_now()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_datetime(value: Any) -> datetime | None:
    """Parse common RSS/Atom/ISO dates and return an aware UTC datetime."""

    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, (tuple, list)) and len(value) >= 6:
        # feedparser's *_parsed fields are UTC struct_time-like tuples.
        try:
            moment = datetime(*value[:6], tzinfo=timezone.utc)
        except (TypeError, ValueError):
            return None
    else:
        text = str(value).strip()
        if not text:
            return None
        moment = None
        # ISO-8601 first (including a trailing Z).
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            pass
        if moment is None:
            try:
                moment = parsedate_to_datetime(text)
            except (TypeError, ValueError, OverflowError):
                moment = None
        if moment is None:
            # python-dateutil is an existing project dependency, but the
            # standard-library paths above keep the demo usable without it.
            try:
                from dateutil import parser as date_parser  # type: ignore

                moment = date_parser.parse(text)
            except Exception:
                return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._ignored_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript"}:
            self._ignored_depth += 1
        if tag in {"p", "br", "div", "li", "h1", "h2", "h3", "h4"}:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self._ignored_depth:
            self._ignored_depth -= 1
        if tag in {"p", "div", "li", "h1", "h2", "h3", "h4"}:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._ignored_depth:
            self.parts.append(data)


def clean_html_text(value: Any, *, max_chars: int | None = None) -> str:
    if value is None:
        return ""
    text = str(value)
    if "<" in text and ">" in text:
        parser = _TextExtractor()
        try:
            parser.feed(text)
            parser.close()
            text = " ".join(parser.parts)
        except Exception:
            text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([,.;:!?%])", r"\1", text)
    if max_chars is not None and len(text) > max_chars:
        text = text[:max_chars].rsplit(" ", 1)[0].rstrip() + "…"
    return text


def normalize_whitespace(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def normalize_title(value: Any) -> str:
    text = clean_html_text(value).casefold()
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def canonicalize_url(value: Any) -> str:
    """Canonicalize a URL for identity/dedupe while preserving its path."""

    text = normalize_whitespace(value)
    if not text:
        return ""
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return text
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    netloc = host
    if parsed.username:
        netloc = parsed.username + "@" + netloc
    if port:
        netloc = f"{netloc}:{port}"
    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    if len(path) > 1:
        path = path.rstrip("/")
    query_items = []
    for key, item_value in parse_qsl(parsed.query, keep_blank_values=True):
        lowered = key.casefold()
        if lowered.startswith("utm_") or lowered in _TRACKING_QUERY_KEYS:
            continue
        query_items.append((key, item_value))
    query = urlencode(sorted(query_items), doseq=True)
    return urlunparse((scheme, netloc, path, "", query, ""))


def url_domain(value: Any) -> str:
    parsed = urlparse(str(value or ""))
    return (parsed.hostname or "").lower().removeprefix("www.")


def sha256_text(*parts: Any) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(str(part or "").encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def slugify(value: Any, *, fallback: str = "news", max_length: int = 80) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = text.encode("ascii", "ignore").decode("ascii").casefold()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    if len(text) > max_length:
        text = text[:max_length].rsplit("-", 1)[0].strip("-")
    return text or fallback


def canonical_category(value: Any, *, default: str = "International") -> str:
    text = normalize_whitespace(value)
    if text in CATEGORIES:
        return text
    return _CATEGORY_ALIASES.get(text.casefold(), default)


def category_slug(value: Any) -> str:
    return slugify(canonical_category(value), fallback="international")


def detect_language(text: Any, *, fallback: str = "en") -> tuple[str, float]:
    """Small deterministic Bengali/English detector with a confidence."""

    value = str(text or "")
    bengali = len(re.findall(r"[\u0980-\u09FF]", value))
    latin = len(re.findall(r"[A-Za-z]", value))
    total = bengali + latin
    if total == 0:
        return fallback, 0.0
    if bengali / total >= 0.20:
        return "bn", round(min(0.99, 0.55 + (bengali / total) * 0.45), 3)
    if latin:
        return "en", round(min(0.99, 0.55 + (latin / total) * 0.45), 3)
    return fallback, 0.0


def word_count(text: Any) -> int:
    return sum(1 for token in str(text or "").split() if any(char.isalnum() for char in token))


def truncate_text(text: Any, max_chars: int, *, ellipsis: bool = True) -> str:
    value = normalize_whitespace(text)
    if len(value) <= max_chars:
        return value
    limit = max_chars - 1 if ellipsis else max_chars
    cut = value[:limit].rsplit(" ", 1)[0].rstrip(" ,;:.-")
    if not cut:
        cut = value[:limit].rstrip()
    return cut + ("…" if ellipsis else "")


def read_json(path: str | Path, default: Any = None) -> Any:
    file_path = Path(path)
    if not file_path.exists():
        return default
    with file_path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def atomic_write_json(path: str | Path, data: Any) -> Path:
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = file_path.with_name(f".{file_path.name}.tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(temporary, file_path)
    return file_path


def append_audit_event(
    path: str | Path,
    *,
    action: str,
    actor: str = "system",
    article_id: str | None = None,
    reason: str = "",
    before: Any = None,
    after: Any = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    event = {
        "timestamp": iso_utc(),
        "action": action,
        "actor": actor,
        "article_id": article_id,
        "reason": reason,
        "before": before,
        "after": after,
        "details": details or {},
    }
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    with file_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False) + "\n")
    return event


def unique_preserving_order(values: Iterable[Any]) -> list[Any]:
    seen: set[str] = set()
    result: list[Any] = []
    for value in values:
        key = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        if key not in seen:
            seen.add(key)
            result.append(value)
    return result

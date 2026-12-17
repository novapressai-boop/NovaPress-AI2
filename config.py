"""NovaPress AI configuration.

Secrets are never stored in this file.  Optional integrations read their
credentials from environment variables at call time (see ``.env.example``).
"""

from __future__ import annotations

import os
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
SOURCE_DIR = DATA_DIR / "sources"
KEYWORDS_DIR = DATA_DIR / "keywords"
OUTPUT_DIR = Path(os.environ.get("NOVAPRESS_OUTPUT_DIR", DATA_DIR / "output"))
DEMO_DIR = DATA_DIR / "demo"

NEWS_OUTPUT_FILE = OUTPUT_DIR / "news_output.json"
RAW_ITEMS_FILE = OUTPUT_DIR / "raw_items.json"
SOURCE_HEALTH_FILE = OUTPUT_DIR / "source_health.json"
ANALYZED_OUTPUT_FILE = OUTPUT_DIR / "analyzed_news.json"
ARTICLES_FILE = OUTPUT_DIR / "articles.json"
PUBLISHED_FILE = OUTPUT_DIR / "published_news.json"
AUDIT_LOG_FILE = OUTPUT_DIR / "audit_log.jsonl"


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _float_env(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


MAX_NEWS_PER_SOURCE = _int_env("NOVAPRESS_MAX_NEWS_PER_SOURCE", 5)
MAX_RAW_ENTRIES_PER_SOURCE = _int_env("NOVAPRESS_MAX_RAW_ENTRIES_PER_SOURCE", 50)
FEED_TIMEOUT_SECONDS = _float_env("NOVAPRESS_FEED_TIMEOUT_SECONDS", 15.0)
FEED_MAX_BYTES = _int_env("NOVAPRESS_FEED_MAX_BYTES", 5_000_000)
FEED_BROKEN_FAILURE_THRESHOLD = _int_env("NOVAPRESS_FEED_BROKEN_FAILURES", 5)
USER_AGENT = os.environ.get("NOVAPRESS_USER_AGENT", "NovaPressAI/2.0 (+editor-first MVP)")

SITE_BASE_URL = os.environ.get("NOVAPRESS_SITE_BASE_URL", "").rstrip("/")
SITE_NAME = os.environ.get("NOVAPRESS_SITE_NAME", "NovaPress AI")

# Optional LLM drafting.  The key itself is read only in agents.writer.
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")

"""Compatibility wrapper around the normalized collector."""

from __future__ import annotations

from typing import Any

from agents.collector import collect_news


def run_news_hunter(**kwargs: Any) -> list[dict[str, Any]]:
    news = collect_news(**kwargs)
    print(f"Collected {len(news)} news articles.")
    return news


if __name__ == "__main__":
    run_news_hunter()

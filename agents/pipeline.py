"""End-to-end editor-first pipeline orchestration."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import config
from agents.analyzer import analyze_all_news
from agents.collector import NewsCollector, load_source_registry
from agents.common import append_audit_event, atomic_write_json, read_json
from agents.writer import process_articles


def output_paths(output_dir: str | Path | None = None) -> dict[str, Path]:
    directory = Path(output_dir or config.OUTPUT_DIR)
    return {
        "dir": directory,
        "news": directory / "news_output.json",
        "raw": directory / "raw_items.json",
        "health": directory / "source_health.json",
        "analyzed": directory / "analyzed_news.json",
        "articles": directory / "articles.json",
        "published": directory / "published_news.json",
        "audit": directory / "audit_log.jsonl",
        "settings": directory / "admin_settings.json",
        "outbox": directory / "marketing_outbox.json",
    }


def _summary(paths: dict[str, Path], collected: list, analyzed: list, drafts: list) -> dict[str, Any]:
    return {
        "output_dir": str(paths["dir"]),
        "collected": len(collected),
        "analyzed": len(analyzed),
        "primary_articles": sum(1 for item in analyzed if item.get("is_primary")),
        "drafts": len(drafts),
        "editor_review": sum(1 for item in drafts if item.get("state") == "editor_review"),
        "quality_hold": sum(1 for item in drafts if item.get("state") == "quality_hold"),
        "publishing": "manual approval required; nothing was auto-published",
        "files": {key: str(value) for key, value in paths.items() if key != "dir"},
    }


def run_pipeline(
    *,
    output_dir: str | Path | None = None,
    sources_dir: str | Path | None = None,
    max_per_source: int | None = None,
    use_gemini: bool = False,
    collected_articles: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run collect -> analyze -> draft -> quality gate.  Never auto-publish."""

    paths = output_paths(output_dir)
    paths["dir"].mkdir(parents=True, exist_ok=True)
    if collected_articles is None:
        collector = NewsCollector(
            sources_dir=sources_dir,
            output_file=paths["news"],
            health_file=paths["health"],
            raw_file=paths["raw"],
            max_per_source=max_per_source,
        )
        collected = collector.collect_news()
    else:
        collected = list(collected_articles)
        atomic_write_json(paths["news"], collected)
    analyzed = analyze_all_news(articles=collected, output_file=paths["analyzed"])
    drafts = process_articles(analyzed, output_file=paths["articles"], use_gemini=use_gemini)
    append_audit_event(
        paths["audit"],
        action="pipeline_run",
        actor="system",
        details={
            "collected": len(collected),
            "analyzed": len(analyzed),
            "drafts": len(drafts),
            "use_gemini": bool(use_gemini),
            "auto_published": False,
        },
    )
    return _summary(paths, collected, analyzed, drafts)


def run_demo(output_dir: str | Path | None = None) -> dict[str, Any]:
    """Run the complete offline fixture pipeline without network or keys."""

    fixture = config.DEMO_DIR / "sample_articles.json"
    articles = read_json(fixture, default=[])
    if not isinstance(articles, list) or not articles:
        raise RuntimeError(f"Demo fixture is missing or empty: {fixture}")
    return run_pipeline(
        output_dir=output_dir or (config.OUTPUT_DIR / "demo"),
        collected_articles=articles,
        use_gemini=False,
    )


def validate_sources(sources_dir: str | Path | None = None) -> dict[str, Any]:
    registry = load_source_registry(sources_dir)
    return {
        "valid_sources": len(registry["sources"]),
        "sources": [
            {
                "source_id": item["source_id"],
                "name": item["name"],
                "category": item["category"],
                "language": item["language"],
                "trust_tier": item["trust_tier"],
                "status": item["status"],
            }
            for item in registry["sources"]
        ],
        "duplicates": registry["duplicates"],
        "errors": registry["errors"],
    }

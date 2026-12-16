"""NovaPress AI command-line interface.

Default behaviour is editor-first: collect, analyze, draft, and quality
check.  Publishing always requires an explicit editorial approval action.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import config
from agents.analyzer import analyze_all_news
from agents.collector import NewsCollector
from agents.common import read_json
from agents.editorial import EditorialStore
from agents.marketing import destination_status, enqueue_marketing, load_outbox, load_settings
from agents.pipeline import output_paths, run_demo, run_pipeline, validate_sources
from agents.writer import process_articles


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _store(output_dir: str | None) -> EditorialStore:
    paths = output_paths(output_dir)
    return EditorialStore(paths["articles"], paths["published"], paths["audit"])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="novapress", description="NovaPress AI editor-first news agent")
    subparsers = parser.add_subparsers(dest="command")

    def output_arg(command: argparse.ArgumentParser) -> None:
        command.add_argument("--output-dir", default=None, help="State/output directory (default: data/output)")

    pipeline = subparsers.add_parser("pipeline", help="Collect, analyze, draft, and quality-check; never auto-publish")
    output_arg(pipeline)
    pipeline.add_argument("--sources-dir", default=None)
    pipeline.add_argument("--limit", type=int, default=None, help="Maximum articles per source")
    pipeline.add_argument("--gemini", action="store_true", help="Use optional Gemini drafting if env key/package are available")

    subparsers.add_parser("run", help="Alias for pipeline").add_argument("--output-dir", default=None)

    demo = subparsers.add_parser("demo", help="Run the offline fixture pipeline")
    output_arg(demo)

    sources = subparsers.add_parser("sources", help="Validate the source registry")
    sources.add_argument("--sources-dir", default=None)

    collect = subparsers.add_parser("collect", help="Collect normalized articles from RSS/Atom feeds")
    output_arg(collect)
    collect.add_argument("--sources-dir", default=None)
    collect.add_argument("--limit", type=int, default=None)

    analyze = subparsers.add_parser("analyze", help="Cluster and analyze collected articles")
    output_arg(analyze)
    analyze.add_argument("--input", default=None, help="Collected articles JSON")

    write = subparsers.add_parser("write", help="Create SEO drafts from analyzed articles")
    output_arg(write)
    write.add_argument("--input", default=None, help="Analyzed articles JSON")
    write.add_argument("--limit", type=int, default=None)
    write.add_argument("--gemini", action="store_true")

    review = subparsers.add_parser("review", help="Editorial review queue")
    review_sub = review.add_subparsers(dest="review_command", required=True)
    review_list = review_sub.add_parser("list")
    output_arg(review_list)
    review_list.add_argument("--state", default=None)
    review_show = review_sub.add_parser("show")
    output_arg(review_show)
    review_show.add_argument("article_id")
    for action in ("approve", "reject", "hold"):
        command = review_sub.add_parser(action)
        output_arg(command)
        command.add_argument("article_id")
        command.add_argument("--actor", default="editor")
        command.add_argument("--reason", default="")

    schedule = subparsers.add_parser("schedule", help="Schedule an approved article")
    output_arg(schedule)
    schedule.add_argument("article_id")
    schedule.add_argument("scheduled_for", help="ISO/RFC date-time")
    schedule.add_argument("--actor", default="editor")

    publish = subparsers.add_parser("publish", help="Publish one approved article to the local store")
    output_arg(publish)
    publish.add_argument("article_id")
    publish.add_argument("--actor", default="editor")

    publish_due = subparsers.add_parser("publish-due", help="Publish scheduled articles that are due")
    output_arg(publish_due)
    publish_due.add_argument("--actor", default="editor")

    published = subparsers.add_parser("published", help="List locally published articles")
    output_arg(published)
    published.add_argument("--all", action="store_true", help="Include retracted records")

    correct = subparsers.add_parser("correct", help="Record a correction to a published article")
    output_arg(correct)
    correct.add_argument("article_id")
    correct.add_argument("--text", required=True)
    correct.add_argument("--reason", default="")
    correct.add_argument("--actor", default="editor")

    retract = subparsers.add_parser("retract", help="Retract a published article")
    output_arg(retract)
    retract.add_argument("article_id")
    retract.add_argument("--reason", required=True)
    retract.add_argument("--actor", default="editor")

    marketing = subparsers.add_parser("marketing", help="Destination status and local outbox")
    marketing_sub = marketing.add_subparsers(dest="marketing_command", required=True)
    marketing_status = marketing_sub.add_parser("status")
    output_arg(marketing_status)
    marketing_list = marketing_sub.add_parser("list")
    output_arg(marketing_list)
    marketing_enqueue = marketing_sub.add_parser("enqueue")
    output_arg(marketing_enqueue)
    marketing_enqueue.add_argument("article_id")
    marketing_enqueue.add_argument("destinations", nargs="+", help="blogger facebook x instagram threads medium")
    marketing_enqueue.add_argument("--actor", default="editor")

    audit = subparsers.add_parser("audit", help="Show recent audit-log events")
    output_arg(audit)
    audit.add_argument("--article-id", default=None)
    audit.add_argument("--limit", type=int, default=50)

    admin = subparsers.add_parser("admin", help="Run the minimal local admin panel")
    output_arg(admin)
    admin.add_argument("--host", default="127.0.0.1")
    admin.add_argument("--port", type=int, default=8765)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    command = args.command or "pipeline"
    try:
        if command in {"pipeline", "run"}:
            summary = run_pipeline(
                output_dir=getattr(args, "output_dir", None),
                sources_dir=getattr(args, "sources_dir", None),
                max_per_source=getattr(args, "limit", None),
                use_gemini=bool(getattr(args, "gemini", False)),
            )
            _print_json(summary)
        elif command == "demo":
            _print_json(run_demo(args.output_dir))
        elif command == "sources":
            _print_json(validate_sources(args.sources_dir))
        elif command == "collect":
            paths = output_paths(args.output_dir)
            collector = NewsCollector(
                sources_dir=args.sources_dir,
                output_file=paths["news"],
                health_file=paths["health"],
                raw_file=paths["raw"],
                max_per_source=args.limit,
            )
            articles = collector.collect_news()
            _print_json({"collected": len(articles), "health": collector.health, "registry_errors": collector.registry["errors"]})
        elif command == "analyze":
            paths = output_paths(args.output_dir)
            analyzed = analyze_all_news(input_file=args.input or paths["news"], output_file=paths["analyzed"])
            _print_json({"analyzed": len(analyzed), "primary": sum(1 for item in analyzed if item.get("is_primary"))})
        elif command == "write":
            paths = output_paths(args.output_dir)
            data = read_json(Path(args.input or paths["analyzed"]), default=[])
            drafts = process_articles(
                data if isinstance(data, list) else [],
                output_file=paths["articles"],
                limit=args.limit,
                use_gemini=args.gemini,
            )
            _print_json({"drafts": len(drafts), "states": {state: sum(1 for item in drafts if item.get("state") == state) for state in ("editor_review", "quality_hold")}})
        elif command == "review":
            store = _store(args.output_dir)
            if args.review_command == "list":
                _print_json(store.list_queue(state=args.state))
            elif args.review_command == "show":
                article = next(
                    (item for item in store.load_articles() if str(item.get("id")) == args.article_id or str(item.get("slug")) == args.article_id),
                    None,
                )
                if article is None:
                    raise KeyError(f"Article not found: {args.article_id}")
                _print_json(article)
            else:
                article = store.decide(args.article_id, args.review_command, actor=args.actor, reason=args.reason)
                _print_json({"id": article["id"], "state": article["state"], "editorial": article["editorial"]})
        elif command == "schedule":
            article = _store(args.output_dir).schedule(args.article_id, args.scheduled_for, actor=args.actor)
            _print_json({"id": article["id"], "state": article["state"], "scheduled_for": article["scheduled_for"]})
        elif command == "publish":
            record = _store(args.output_dir).publish(args.article_id, actor=args.actor)
            _print_json({"id": record["id"], "state": record["state"], "published_at": record["published_at"]})
        elif command == "publish-due":
            records = _store(args.output_dir).publish_due(actor=args.actor)
            _print_json({"published": [record["id"] for record in records]})
        elif command == "published":
            records = _store(args.output_dir).load_published(active_only=not args.all)
            _print_json(
                [
                    {"id": item.get("id"), "slug": item.get("slug"), "title": item.get("title"), "state": item.get("state")}
                    for item in records
                ]
            )
        elif command == "correct":
            record = _store(args.output_dir).correct(args.article_id, args.text, actor=args.actor, reason=args.reason)
            _print_json({"id": record["id"], "state": record["state"], "corrections": record.get("corrections", [])})
        elif command == "retract":
            record = _store(args.output_dir).retract(args.article_id, actor=args.actor, reason=args.reason)
            _print_json({"id": record["id"], "state": record["state"], "retraction": record.get("retraction")})
        elif command == "marketing":
            paths = output_paths(args.output_dir)
            if args.marketing_command == "status":
                _print_json(destination_status(load_settings(paths["settings"])))
            elif args.marketing_command == "list":
                _print_json(load_outbox(paths["outbox"]))
            elif args.marketing_command == "enqueue":
                store = _store(args.output_dir)
                article = next((item for item in store.load_articles() if str(item.get("id")) == args.article_id), None)
                if article is None:
                    raise KeyError(f"Article not found: {args.article_id}")
                records = enqueue_marketing(
                    article,
                    args.destinations,
                    outbox_file=paths["outbox"],
                    settings=load_settings(paths["settings"]),
                    actor=args.actor,
                    audit_file=paths["audit"],
                )
                _print_json(records)
        elif command == "audit":
            paths = output_paths(args.output_dir)
            events = []
            if paths["audit"].exists():
                for line in paths["audit"].read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        events.append(json.loads(line))
            if args.article_id:
                events = [event for event in events if str(event.get("article_id")) == args.article_id]
            _print_json(events[-max(0, args.limit):])
        elif command == "admin":
            from agents.admin_panel import serve_admin

            serve_admin(host=args.host, port=args.port, output_dir=args.output_dir)
        else:
            parser.error(f"Unknown command: {command}")
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

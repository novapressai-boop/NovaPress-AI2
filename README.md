# NovaPress AI

NovaPress AI is an editor-first, free-first news aggregation and SEO
publishing MVP for Bangladesh, International, Sports, Technology, and
Women's Lifestyle coverage.

The core agent is the priority and is usable locally without an API key:

```text
RSS/Atom sources
  -> source registry + feed health
  -> normalized articles + raw items
  -> duplicate/event clustering
  -> deterministic analysis (category, keywords, entities, scores, flags)
  -> source-grounded SEO draft + image prompts
  -> deterministic quality gate
  -> manual editor approval
  -> local published store + marketing outbox
```

Nothing is auto-published. Sensitive stories and every draft in this MVP
require human editorial approval before local publication.

## Quick start (free/default mode)

Requirements: Python 3.10+ recommended. The offline demo and tests use the
standard library; no network or API key is required.

```bash
python3 main.py demo --output-dir data/output/demo
python3 main.py review list --output-dir data/output/demo
python3 main.py review approve demo-tech-1 --output-dir data/output/demo --reason "Checked source"
python3 main.py publish demo-tech-1 --output-dir data/output/demo
python3 main.py published --output-dir data/output/demo
```

Run the test suite:

```bash
python3 -m unittest discover -s tests -v
```

Validate the configured source registry:

```bash
python3 main.py sources
```

Run against the configured live RSS/Atom feeds:

```bash
python3 main.py pipeline --limit 5
python3 main.py review list
```

Optional existing packages (`feedparser`, `requests`, `beautifulsoup4`,
`python-dateutil`) are used opportunistically when installed:

```bash
python3 -m pip install -r requirements.txt
```

## CLI

```bash
python3 main.py collect --limit 5
python3 main.py analyze
python3 main.py write
python3 main.py pipeline --limit 5

python3 main.py review list --state editor_review
python3 main.py review approve ARTICLE_ID --reason "Checked source"
python3 main.py review hold ARTICLE_ID --reason "Needs corroboration"
python3 main.py review reject ARTICLE_ID --reason "Not suitable"
python3 main.py schedule ARTICLE_ID 2026-12-18T09:00:00+06:00
python3 main.py publish ARTICLE_ID
python3 main.py publish-due
python3 main.py correct ARTICLE_ID --text "Correction: ..." --reason "Source clarification"
python3 main.py retract ARTICLE_ID --reason "Source withdrew the report"

python3 main.py marketing status
python3 main.py marketing enqueue ARTICLE_ID blogger facebook x
python3 main.py marketing list
python3 main.py admin --host 127.0.0.1 --port 8765
```

Most commands accept `--output-dir` so demo/test state can be kept separate
from the default `data/output/` state.

## What the core MVP implements

- Source registry validation, canonical duplicate-feed detection, trust
  tiers, attribution templates, per-source limits, timeouts, response-size
  limits, conditional-request headers, and per-source feed-health records.
- Normalized article records with original/canonical links, UTC publication
  time when parseable, language/category, authors/tags, featured-image
  extraction from feed media/enclosures/HTML, completeness score, content
  fingerprint, and story fingerprint.
- Exact and near-duplicate event clustering. One primary article is kept
  for drafting and other reports are retained as corroborating sources.
- Deterministic structured analysis: verified category, matched keywords,
  entities, card/editorial summaries, claims, fact-check status, sensitive
  review flags, and explainable 0–100 trending, viral, importance, and
  quality scores with components and version metadata.
- Source-grounded SEO drafts: title, meta description, slug, body, tags,
  FAQ only when the source naturally answers a question, reading time,
  internal-link placeholders, external source references, NewsArticle
  JSON-LD, featured/social image prompts, alt text, caption, and image
  provenance/review fields.
- Deterministic quality gate for completeness, attribution, duplicate
  primary status, language/category, SEO lengths, accessibility alt text,
  schema validity, clickbait phrases, unsupported direct quotes, analysis
  quality, and sensitive-topic review.
- Editorial states and audit log: `discovered`, `analyzed`, `drafted`,
  `quality_hold`, `editor_review`, `approved`, `scheduled`, `published`,
  `updated`, `retracted`, and `archived`.
- Local approval, hold/reject, scheduling, publishing, correction, and
  retraction workflows.
- A local marketing outbox that records intended Blogger/Facebook/X/
  Instagram/Threads/Medium posts without faking external delivery.

## Optional Gemini drafting

Gemini is optional and is never required for the free/default pipeline.
To enable it, install the optional dependency and set the key only in your
environment or a local uncommitted `.env` managed outside Git:

```bash
python3 -m pip install -r requirements-optional.txt
export GEMINI_API_KEY="..."
export GEMINI_MODEL="gemini-2.5-flash"
python3 main.py pipeline --gemini --limit 5
```

If the package or key is absent, or Gemini returns an invalid response,
the writer falls back to the deterministic source-grounded draft.

### Urgent security action: rotate the previously exposed key

A real-looking Gemini API key was previously committed in this public
repository. It has been removed from the current working tree, but removing
it from `HEAD` does **not** erase public Git history. The repository owner
must revoke/rotate that key in Google AI Studio/Google Cloud immediately
and must not reuse it. This project does not rewrite public history.

Never commit `.env`, passwords, OAuth tokens, or API keys. `.env.example`
contains variable names only.

## Sources and categories

Configured sources currently include BBC Bangla, BBC News, BBC Sport, and
TechCrunch. `data/sources/women.json` is intentionally an empty list: no
Women's Lifestyle RSS URL has been invented. Add a verified, permitted
feed there using the same fields as the other source files.

Example source entry:

```json
{
  "source_id": "example-wire",
  "name": "Example Wire",
  "domain": "example.org",
  "rss": "https://example.org/feed.xml",
  "category": "Technology",
  "language": "en",
  "country_scope": "international",
  "trust_tier": 2,
  "status": "active",
  "attribution_template": "Source: Example Wire"
}
```

Before adding a source, check its terms/licensing, attribution rules, and
whether republication or only linking/summarization is permitted.

## Admin panel (secondary, local/web-first)

A minimal standard-library web admin panel is included for local use:

```bash
python3 main.py admin --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765/`. It provides dashboard counts, article
queues, quality failures/warnings, approve/hold/reject/local-publish
actions, source/feed health, destination settings/status, and the local
marketing outbox. It is mobile-friendly and uses the same JSON stores as
the CLI.

Security rules:

- Bind to localhost by default.
- Set `NOVAPRESS_ADMIN_TOKEN` in the environment before exposing it beyond
  localhost.
- The panel accepts only non-secret settings such as a public blog URL or
  social handle. It must not be used to enter passwords or raw tokens.
- Platform credentials belong in environment variables or a future OAuth
  flow with secure token storage.

This is a web-first panel, not an Android APK. A later APK could wrap the
same backend/API, but that is separate work.

## Blogger/Blogspot and marketing destinations

Account connection is a later step; no credentials are required for the
core agent. A Blogger URL supplied for testing is temporary configuration
only, never a permanent hardcoded destination. It can be changed at any
time in the admin panel or through environment configuration:

```bash
export BLOGGER_BLOG_URL="https://temporary-test-blog.blogspot.com"
export BLOGGER_BLOG_ID=""
# Set only through a secure environment/OAuth flow when the adapter is built:
export BLOGGER_ACCESS_TOKEN=""
```

Current destination status can be checked with:

```bash
python3 main.py marketing status
```

The Blogger, Facebook, X, Instagram, Threads, and Medium adapters are not
fake-success implementations. They remain pending until the owner provides
the destination, completes OAuth/developer-app setup, and approves the
adapter. Platform limitations and cost risks include:

- **Blogger/Blogspot:** free hosting, but Google OAuth, blog ID, API quotas,
  and content-policy rules apply.
- **Facebook/Instagram:** Meta developer app, Page/professional account,
  permissions, possible app review, media rules, and quotas.
- **X:** developer app/OAuth and possible paid API tiers depending on plan
  and volume.
- **Threads:** Meta/Threads developer app, OAuth, permissions, and quotas.
- **Medium:** account/integration availability and Medium automation rules
  may limit posting.

Until those steps are complete, approved articles can only be queued in
the local marketing outbox with `blocked_not_configured` or
`blocked_adapter_pending` status.

## Data files

Default generated state is written under `data/output/` and ignored by Git:

- `news_output.json` — normalized collected articles
- `raw_items.json` — raw feed-entry snapshot for audit
- `source_health.json` — registry errors, duplicates, and feed health
- `analyzed_news.json` — clustered/analyzed records
- `articles.json` — SEO drafts and editorial queue
- `published_news.json` — local published/updated/retracted records
- `audit_log.jsonl` — append-only workflow audit events
- `admin_settings.json` — non-secret destination settings
- `marketing_outbox.json` — local intended-post queue

The tracked offline fixture is `data/demo/sample_articles.json`.

## Current limitations / open decisions

This is a tested local MVP, not a full production newsroom platform. Still
remaining or requiring owner decisions:

- Production CMS/website and whether Blogger is the final publishing home
  or only a temporary test destination.
- Real Blogger/Facebook/X/Instagram/Threads/Medium OAuth adapters and
  platform app approvals.
- Image generation provider, image rights workflow, and storage/CDN.
- Hosting, scheduler/worker deployment, backups, monitoring, and alerting.
- Database-backed multi-user editorial dashboard, roles, and multi-tenancy.
- Full fact-checking with external evidence retrieval; the MVP records
  claims/status and routes uncertain/sensitive items to humans.
- Article-page extraction beyond feed content, source licensing review,
  and a verified Women's Lifestyle source.
- Android APK wrapper, if still desired after the web panel/core agent.

## Architecture

- `agents/collector.py` — source registry, feed fetch/parse, normalization
- `agents/analyzer.py` — clustering and deterministic structured analysis
- `agents/writer.py` — deterministic SEO writer + optional Gemini
- `agents/quality.py` — deterministic publication quality gate
- `agents/editorial.py` — review queue, schedule, correction, retraction
- `agents/publisher.py` — local publisher and explicit external stubs
- `agents/marketing.py` — destination settings/status and local outbox
- `agents/admin_panel.py` — minimal stdlib local web admin
- `agents/pipeline.py` — end-to-end orchestration and offline demo
- `main.py` — CLI
- `tests/` — offline `unittest` coverage

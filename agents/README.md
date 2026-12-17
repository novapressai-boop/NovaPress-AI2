# NovaPress AI agents

- `collector.py` — source registry, feed health, normalized collection
- `analyzer.py` — event clustering and deterministic structured analysis
- `writer.py` — source-grounded SEO drafts; optional Gemini via environment
- `quality.py` — deterministic quality gate
- `editorial.py` — approval queue, scheduling, corrections, retractions
- `publisher.py` — local publisher; external adapters are explicit stubs
- `marketing.py` — destination settings/status and local outbox
- `admin_panel.py` — minimal stdlib local web admin
- `pipeline.py` — end-to-end orchestration and offline demo
- `common.py` — shared dependency-light helpers

Importing these modules must not require network access or an API key.

# NovaPress AI data

- `sources/` — validated RSS/Atom source registry JSON files
- `keywords/` — category keyword lists used by the deterministic analyzer
- `demo/sample_articles.json` — tracked offline fixture
- `output/` — generated local state; ignored by Git except `.gitkeep`

Do not store passwords, OAuth tokens, or API keys in this directory.
A temporary test Blogger URL belongs in environment/admin settings, not in
source data or code.

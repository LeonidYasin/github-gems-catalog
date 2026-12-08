# ForkScout / HiddenGems Catalog

Self-hostable catalog of **hidden-gem GitHub repositories (0–50 stars)** and **living, diverged forks** that standard GitHub Search hides by default.

## Features
- **GH Archive Discovery:** Streams hourly `data.gharchive.org` event dumps (`PushEvent`, `ReleaseEvent`, `CreateEvent`), filtering out bots without burning GitHub Search API quotas.
- **Batched GraphQL Enrichment & Fork Divergence:** Fetches README, license, topics, releases, CI workflows, and compares forks against upstream (`ahead_by` commits & upstream staleness).
- **Quality-over-Stars Scoring (0–100):** Ranks projects by documentation, license, releases, CI, and fork improvements instead of star count.
- **SEO-First Trilingual SSR Web UI (`RU` / `EN` / `中文`):** Server-rendered HTML, OpenGraph metadata, `hreflang`, `/topics/<tag>` landing pages, `/sitemap.xml`, `/robots.txt`, and `/submit` for instant manual indexing.
- **SQLite + FTS5 Storage:** Zero external DB dependencies, full-text search across repo names, descriptions, topics, and README excerpts.

## Quick Start

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Initialize DB
gems-catalog init-db

# Optional: set GEMS_GITHUB_TOKEN=ghp_... for GraphQL batch enrichment
# Pull candidates from GH Archive (2 hours ago) and enrich
gems-catalog ingest-gharchive --hours-ago 2
gems-catalog enrich --batches 3

# Start web server (http://127.0.0.1:8000)
gems-catalog serve --port 8000
```

## Configuration (`GEMS_*` environment variables)
- `GEMS_GITHUB_TOKEN`: GitHub PAT for GraphQL batch enrichment (optional for single `/submit` via REST fallback).
- `GEMS_DATABASE_PATH`: Path to SQLite file (default: `data/catalog.db`).
- `GEMS_BASE_URL`: Canonical base URL for `sitemap.xml` (default: `http://127.0.0.1:8000`).
- `GEMS_MIN_QUALITY_SCORE`: Minimum score to index (default: `35.0`).
- `GEMS_DEFAULT_LANG`: Default UI language (`ru`, `en`, `zh`).
- `GEMS_AUTO_SYNC_ENABLED`: Enable built-in background GH Archive + enrichment loop on server start (default: `true`).
- `GEMS_AUTO_SYNC_INTERVAL_SECONDS`: Interval between sync cycles in seconds (default: `1800`).
- `GEMS_AUTO_SYNC_BATCHES`: GraphQL/REST batches processed per cycle (default: `3`).

## Tests

```bash
pytest
```

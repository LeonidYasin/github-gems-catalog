"""CLI entrypoints for initialization, GH Archive ingestion, enrichment, and serving."""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone

import uvicorn

from catalog.config import settings
from catalog.db.repo import CatalogDB
from catalog.ingest.gh_archive import fetch_gharchive_hour
from catalog.ingest.graphql_enricher import enrich_batch


async def _cmd_init_db() -> None:
    db = CatalogDB(settings.database_path)
    await db.init_db()
    print(f"Initialized database at {settings.database_path}")


async def _cmd_ingest_gharchive(hours_ago: int) -> None:
    target = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    candidates = await fetch_gharchive_hour(target)
    db = CatalogDB(settings.database_path)
    await db.init_db()
    inserted = await db.enqueue_candidates(candidates, source="gharchive")
    print(f"Fetched {len(candidates)} candidates from {target:%Y-%m-%d %H:00Z}; queued {inserted} rows.")


async def _cmd_enrich(batches: int) -> None:
    db = CatalogDB(settings.database_path)
    await db.init_db()
    saved = 0
    for _ in range(batches):
        slugs = await db.pop_candidates(limit=settings.graphql_batch_size)
        if not slugs:
            break
        records = await enrich_batch(slugs, token=settings.github_token)
        for rec in records:
            if rec.quality_score >= settings.min_quality_score:
                await db.upsert_repository(rec)
                saved += 1
    print(f"Enriched and saved {saved} repositories meeting quality >= {settings.min_quality_score}.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="gems-catalog")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="Initialize SQLite FTS5 database")

    p_gha = sub.add_parser("ingest-gharchive", help="Fetch candidates from GH Archive")
    p_gha.add_argument("--hours-ago", type=int, default=2, help="Hours ago UTC to fetch")

    p_enr = sub.add_parser("enrich", help="Enrich queued candidates via GitHub API")
    p_enr.add_argument("--batches", type=int, default=5, help="Number of batches to process")

    p_srv = sub.add_parser("serve", help="Run FastAPI catalog server")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8000)

    args = parser.parse_args()
    if args.command == "init-db":
        asyncio.run(_cmd_init_db())
    elif args.command == "ingest-gharchive":
        asyncio.run(_cmd_ingest_gharchive(args.hours_ago))
    elif args.command == "enrich":
        asyncio.run(_cmd_enrich(args.batches))
    elif args.command == "serve":
        uvicorn.run("catalog.web.app:app", host=args.host, port=args.port, reload=False)


if __name__ == "__main__":
    main()

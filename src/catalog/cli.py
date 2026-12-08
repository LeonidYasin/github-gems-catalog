"""CLI entrypoints for initialization, GH Archive ingestion, enrichment, and serving."""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone

import uvicorn

from catalog.ai.gemma_analyzer import analyze_repository, probe_edgebridge
from catalog.config import settings
from catalog.db.repo import CatalogDB
from catalog.ingest.backfill import run_one_random_backfill_slot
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
    inserted = await db.enqueue_candidates(
        candidates, source="gharchive", ttl_days=settings.recheck_ttl_days
    )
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
        await db.mark_checked(slugs)
        for rec in records:
            if rec.quality_score >= settings.min_quality_score:
                await db.upsert_repository(rec)
                saved += 1
    print(f"Enriched and saved {saved} repositories meeting quality >= {settings.min_quality_score}.")


async def _cmd_init_backfill(days: int) -> None:
    db = CatalogDB(settings.database_path)
    await db.init_db()
    inserted = await db.init_backfill_grid(days=days)
    cal = await db.get_backfill_calendar()
    s = cal["summary"]
    print(
        f"Backfill calendar ready: +{inserted} new slots "
        f"(total={s['total_slots']}, done={s['done']}, pending={s['pending']})."
    )


async def _cmd_backfill_step() -> None:
    db = CatalogDB(settings.database_path)
    await db.init_db()
    res = await run_one_random_backfill_slot(db)
    print(res)


async def _cmd_backfill_run(delay_seconds: int, max_slots: int) -> None:
    db = CatalogDB(settings.database_path)
    await db.init_db()
    processed = 0
    while max_slots <= 0 or processed < max_slots:
        res = await run_one_random_backfill_slot(db)
        print(res)
        if res.get("status") == "empty":
            break
        processed += 1
        if delay_seconds > 0:
            await asyncio.sleep(delay_seconds)


async def _cmd_rescore() -> None:
    db = CatalogDB(settings.database_path)
    await db.init_db()
    updated = await db.rescore_all()
    print(f"Rescored {updated} repositories with continuous quality formula.")


async def _cmd_analyze_ai(limit: int) -> None:
    ready, model_id, engine_info = await probe_edgebridge(
        settings.ai_base_url, settings.ai_api_key, settings.ai_model
    )
    if not ready:
        print(f"EdgeBridge AI is not ready at {settings.ai_base_url}")
        return
    print(f"Connected to {model_id} ({engine_info})")
    db = CatalogDB(settings.database_path)
    await db.init_db()
    done = 0
    for _ in range(limit):
        repo = await db.next_unanalyzed_repo(settings.ai_min_quality_score)
        if not repo:
            break
        res = await analyze_repository(
            repo, settings.ai_base_url, model_id, settings.ai_api_key
        )
        combined = await db.save_ai_analysis(
            repo["full_name"],
            ai_score=res.ai_score,
            category=res.category,
            is_spam=res.is_spam,
            summary_ru=res.summary_ru,
            ai_weight=settings.ai_weight,
        )
        done += 1
        print(f"[{done}] {repo['full_name']} -> AI={res.ai_score}/10 ({res.category}), combined={combined}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="gems-catalog")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="Initialize SQLite FTS5 database")
    sub.add_parser("rescore", help="Recompute quality scores for all stored repositories")

    p_ai = sub.add_parser("analyze-ai", help="Run Gemma 4 analysis via EdgeBridge AI")
    p_ai.add_argument("--limit", type=int, default=20, help="Max repositories to analyze")

    p_gha = sub.add_parser("ingest-gharchive", help="Fetch candidates from GH Archive")
    p_gha.add_argument("--hours-ago", type=int, default=2, help="Hours ago UTC to fetch")

    p_enr = sub.add_parser("enrich", help="Enrich queued candidates via GitHub API")
    p_enr.add_argument("--batches", type=int, default=5, help="Number of batches to process")

    p_ibf = sub.add_parser("init-backfill", help="Populate 180-day x 24h backfill calendar grid")
    p_ibf.add_argument("--days", type=int, default=settings.backfill_days, help="Number of days")

    sub.add_parser("backfill-step", help="Process 1 random pending slot from the backfill grid")

    p_bfr = sub.add_parser("backfill-run", help="Continuously process random pending slots")
    p_bfr.add_argument("--delay", type=int, default=5, help="Seconds between archive downloads")
    p_bfr.add_argument("--max-slots", type=int, default=0, help="Max slots to process (0=unlimited)")

    p_srv = sub.add_parser("serve", help="Run FastAPI catalog server")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8000)

    args = parser.parse_args()
    if args.command == "init-db":
        asyncio.run(_cmd_init_db())
    elif args.command == "rescore":
        asyncio.run(_cmd_rescore())
    elif args.command == "analyze-ai":
        asyncio.run(_cmd_analyze_ai(args.limit))
    elif args.command == "ingest-gharchive":
        asyncio.run(_cmd_ingest_gharchive(args.hours_ago))
    elif args.command == "enrich":
        asyncio.run(_cmd_enrich(args.batches))
    elif args.command == "init-backfill":
        asyncio.run(_cmd_init_backfill(args.days))
    elif args.command == "backfill-step":
        asyncio.run(_cmd_backfill_step())
    elif args.command == "backfill-run":
        asyncio.run(_cmd_backfill_run(args.delay, args.max_slots))
    elif args.command == "serve":
        uvicorn.run("catalog.web.app:app", host=args.host, port=args.port, reload=False)


if __name__ == "__main__":
    main()

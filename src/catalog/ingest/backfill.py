"""Random-order 180-day GH Archive backfill worker (on-demand only)."""

from __future__ import annotations

import gzip
import io
from datetime import datetime, timezone
from typing import Any

import httpx

from catalog.config import settings
from catalog.db.repo import CatalogDB
from catalog.ingest.gh_archive import (
    extract_prioritized_candidates_from_lines,
    gharchive_url_for_hour,
)


async def run_one_random_backfill_slot(
    db: CatalogDB,
    client: httpx.AsyncClient | None = None,
    preferred_hour_key: str | None = None,
) -> dict[str, Any]:
    """Pick 1 pending slot from backfill_grid, stream & enqueue, mark done."""
    slot = await db.pick_random_pending_slot(preferred_hour_key=preferred_hour_key)
    if not slot:
        return {"status": "empty", "message": "No pending slots left in backfill_grid."}

    hour_key = slot["hour_key"]
    dt = datetime.strptime(slot["day_date"], "%Y-%m-%d").replace(
        hour=int(slot["hour_utc"]), tzinfo=timezone.utc
    )
    url = gharchive_url_for_hour(dt)

    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=90.0, follow_redirects=True)
    try:
        resp = await client.get(url)
        resp.raise_for_status()
        with gzip.GzipFile(fileobj=io.BytesIO(resp.content)) as gz:
            text_stream = io.TextIOWrapper(gz, encoding="utf-8", errors="replace")
            prioritized = extract_prioritized_candidates_from_lines(text_stream)

        queued = await db.enqueue_prioritized_candidates(
            prioritized, source="backfill", ttl_days=settings.recheck_ttl_days
        )
        await db.mark_backfill_slot(
            hour_key,
            status="done",
            candidates_found=len(prioritized),
            candidates_queued=queued,
        )
        return {
            "status": "done",
            "hour_key": hour_key,
            "candidates_found": len(prioritized),
            "candidates_queued": queued,
        }
    except Exception as exc:
        await db.mark_backfill_slot(
            hour_key, status="failed", last_error=str(exc)
        )
        return {"status": "failed", "hour_key": hour_key, "error": str(exc)}
    finally:
        if owns_client:
            await client.aclose()

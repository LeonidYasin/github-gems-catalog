"""Tests for the 180-day x 24h backfill calendar grid and random slot picker."""

from datetime import datetime, timezone
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from catalog.config import settings
from catalog.db.repo import CatalogDB
from catalog.ingest.gh_archive import extract_prioritized_candidates_from_lines
from catalog.web.app import app


@pytest.mark.asyncio
async def test_backfill_grid_init_and_random_pick(tmp_path: Path):
    db = CatalogDB(tmp_path / "bf.db")
    await db.init_db()

    anchor = datetime(2026, 12, 8, 21, 0, tzinfo=timezone.utc)
    inserted = await db.init_backfill_grid(days=7, end_dt=anchor)
    assert inserted == 168

    # Idempotent re-init adds 0
    assert await db.init_backfill_grid(days=7, end_dt=anchor) == 0

    slot = await db.pick_random_pending_slot()
    assert slot is not None
    await db.mark_backfill_slot(
        slot["hour_key"], "done", candidates_found=42, candidates_queued=15
    )

    cal = await db.get_backfill_calendar()
    assert cal["summary"]["total_slots"] == 168
    assert cal["summary"]["done"] == 1
    assert cal["summary"]["pending"] == 167
    assert cal["summary"]["total_candidates_queued"] == 15


def test_prioritized_candidate_extraction():
    import json

    lines = [
        json.dumps({"type": "PushEvent", "actor": {"login": "u1"}, "repo": {"name": "a/single"}, "payload": {"size": 1}}),
        json.dumps({"type": "PushEvent", "actor": {"login": "u2"}, "repo": {"name": "b/multi"}, "payload": {"size": 4}}),
        json.dumps({"type": "ReleaseEvent", "actor": {"login": "u3"}, "repo": {"name": "c/rel"}, "payload": {}}),
    ]
    res = dict(extract_prioritized_candidates_from_lines(lines))
    assert res == {"a/single": 1, "b/multi": 5, "c/rel": 10}


def test_backfill_web_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "database_path", tmp_path / "web_bf.db")
    monkeypatch.setattr(settings, "auto_sync_enabled", False)
    monkeypatch.setattr(settings, "ai_enabled", False)
    with TestClient(app) as tc:
        assert tc.get("/backfill").status_code == 200
        st = tc.get("/api/backfill-status")
        assert st.status_code == 200
        assert st.json()["total_slots"] == 0


@pytest.mark.asyncio
async def test_checked_cache_skips_recently_checked_repos(tmp_path: Path):
    db = CatalogDB(tmp_path / "cache.db")
    await db.init_db()

    await db.mark_checked(["seen/repo"])
    inserted = await db.enqueue_candidates(["seen/repo", "fresh/repo"], ttl_days=14)
    assert inserted == 1
    assert await db.pop_candidates(10) == ["fresh/repo"]

    inserted_prio = await db.enqueue_prioritized_candidates(
        [("seen/repo", 10), ("another/repo", 5)], ttl_days=14
    )
    assert inserted_prio == 1
    assert await db.pop_candidates(10) == ["another/repo"]

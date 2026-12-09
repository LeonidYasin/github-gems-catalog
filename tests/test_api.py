"""Integration tests for SQLite FTS5 storage and FastAPI SSR/API routes."""

from pathlib import Path

import pytest
from starlette.testclient import TestClient

from catalog.config import settings
from catalog.db.repo import CatalogDB, RepositoryRecord
from catalog.web.app import app


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_catalog.db"
    monkeypatch.setattr(settings, "database_path", db_file)
    monkeypatch.setattr(settings, "auto_sync_enabled", False)
    monkeypatch.setattr(settings, "ai_enabled", False)
    with TestClient(app) as tc:
        yield tc


@pytest.mark.asyncio
async def test_db_search_and_fork_filters(tmp_path: Path):
    db = CatalogDB(tmp_path / "unit.db")
    await db.init_db()

    await db.upsert_repository(
        RepositoryRecord(
            full_name="alice/zero-star-cli",
            owner="alice",
            name="zero-star-cli",
            description="Fast backup CLI in Rust",
            language="Rust",
            license_spdx="MIT",
            stars=0,
            is_fork=False,
            has_releases=True,
            latest_release_tag="v0.2.0",
            topics=["cli", "backup"],
            readme_text="# Full README\nFull untrimmed documentation.",
            docs={"CHANGELOG.md": "## v0.2.0\nAdded streaming"},
            quality_score=80.0,
        )
    )
    await db.upsert_repository(
        RepositoryRecord(
            full_name="bob/better-parser",
            owner="bob",
            name="better-parser",
            description="Maintained fork with streaming support",
            language="Python",
            license_spdx="Apache-2.0",
            stars=3,
            is_fork=True,
            parent_full_name="old/parser",
            commits_ahead=12,
            upstream_abandoned=True,
            topics=["parser", "fork"],
            quality_score=75.0,
        )
    )

    items, total = await db.search_repositories(q="backup")
    assert total == 1
    assert items[0]["full_name"] == "alice/zero-star-cli"
    assert items[0]["readme_text"] == "# Full README\nFull untrimmed documentation."
    assert items[0]["docs"] == {"CHANGELOG.md": "## v0.2.0\nAdded streaming"}

    forks, f_total = await db.search_repositories(
        repo_type="fork", upstream_abandoned=True
    )
    assert f_total == 1
    assert forks[0]["full_name"] == "bob/better-parser"


def test_web_routes_trilingual_and_seo(client: TestClient):
    for lang, expected in [
        ("ru", "Каталог"),
        ("en", "Catalog"),
        ("zh", "项目目录"),
    ]:
        resp = client.get(f"/?lang={lang}")
        assert resp.status_code == 200
        assert expected in resp.text

    assert client.get("/about").status_code == 200
    assert client.get("/help").status_code == 200
    assert client.get("/readme").status_code == 200
    assert client.get("/submit").status_code == 200

    sm = client.get("/sitemap.xml")
    assert sm.status_code == 200
    assert "<urlset" in sm.text

    api = client.get("/api/repos?ai_only=true")
    assert api.status_code == 200
    assert api.json()["total"] == 0
    assert client.get("/?preset=ai_done").status_code == 200

    sync_st = client.get("/api/sync-status")
    assert sync_st.status_code == 200
    payload = sync_st.json()
    assert payload["sync"]["state"] == "disabled"
    assert "rate_limit" in payload["sync"]
    assert "next_run_at" in payload["sync"]

    p_sync = client.post("/api/control", json={"target": "sync", "action": "pause"})
    assert p_sync.status_code == 200
    assert p_sync.json()["sync"]["paused"] is True

    r_all = client.post("/api/control", json={"target": "all", "action": "resume"})
    assert r_all.status_code == 200
    assert r_all.json()["sync"]["paused"] is False
    assert r_all.json()["ai"]["paused"] is False

    bad = client.post("/api/control", json={"target": "bad", "action": "pause"})
    assert bad.status_code == 400

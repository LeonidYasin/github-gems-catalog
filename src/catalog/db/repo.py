"""Async SQLite + FTS5 repository layer."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import aiosqlite

SCHEMA_PATH = Path(__file__).parent / "schema.sql"


@dataclass
class RepositoryRecord:
    full_name: str
    owner: str
    name: str
    description: str = ""
    homepage_url: str = ""
    language: str = ""
    license_spdx: str = ""
    stars: int = 0
    forks_count: int = 0
    is_fork: bool = False
    parent_full_name: str = ""
    parent_pushed_at: str = ""
    commits_ahead: int = 0
    upstream_abandoned: bool = False
    readme_length: int = 0
    readme_excerpt: str = ""
    readme_text: str = ""
    docs: dict[str, str] | None = None
    has_releases: bool = False
    latest_release_tag: str = ""
    has_ci: bool = False
    has_tests: bool = False
    has_manifest: bool = False
    total_commits: int = 0
    disk_usage_kb: int = 0
    open_issues: int = 0
    open_prs: int = 0
    created_at: str = ""
    topics: list[str] | None = None
    score_breakdown: dict[str, float] | None = None
    quality_score: float = 0.0
    ai_score: float | None = None
    ai_category: str = ""
    ai_summary_ru: str = ""
    ai_is_spam: bool = False
    ai_analyzed_at: str = ""
    combined_score: float | None = None
    pushed_at: str = ""
    indexed_at: str = ""

    def to_row(self) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        return {
            "full_name": self.full_name,
            "owner": self.owner,
            "name": self.name,
            "description": self.description or "",
            "homepage_url": self.homepage_url or "",
            "language": self.language or "",
            "license_spdx": self.license_spdx or "",
            "stars": int(self.stars),
            "forks_count": int(self.forks_count),
            "is_fork": int(self.is_fork),
            "parent_full_name": self.parent_full_name or "",
            "parent_pushed_at": self.parent_pushed_at or "",
            "commits_ahead": int(self.commits_ahead),
            "upstream_abandoned": int(self.upstream_abandoned),
            "readme_length": int(self.readme_length),
            "readme_excerpt": self.readme_excerpt or "",
            "readme_text": self.readme_text or "",
            "docs_json": json.dumps(self.docs or {}, ensure_ascii=False),
            "has_releases": int(self.has_releases),
            "latest_release_tag": self.latest_release_tag or "",
            "has_ci": int(self.has_ci),
            "has_tests": int(self.has_tests),
            "has_manifest": int(self.has_manifest),
            "total_commits": int(self.total_commits),
            "disk_usage_kb": int(self.disk_usage_kb),
            "open_issues": int(self.open_issues),
            "open_prs": int(self.open_prs),
            "created_at": self.created_at or "",
            "topics_json": json.dumps(self.topics or [], ensure_ascii=False),
            "score_breakdown_json": json.dumps(self.score_breakdown or {}, ensure_ascii=False),
            "quality_score": float(self.quality_score),
            "combined_score": float(
                self.combined_score if self.combined_score is not None else self.quality_score
            ),
            "pushed_at": self.pushed_at or now,
            "indexed_at": self.indexed_at or now,
        }


def _row_to_dict(row: aiosqlite.Row) -> dict[str, Any]:
    d = dict(row)
    d["is_fork"] = bool(d["is_fork"])
    d["upstream_abandoned"] = bool(d["upstream_abandoned"])
    d["has_releases"] = bool(d["has_releases"])
    d["has_ci"] = bool(d["has_ci"])
    d["has_tests"] = bool(d.get("has_tests", 0))
    d["has_manifest"] = bool(d.get("has_manifest", 0))
    d["ai_is_spam"] = bool(d.get("ai_is_spam", 0))
    try:
        d["topics"] = json.loads(d.pop("topics_json", "[]"))
    except json.JSONDecodeError:
        d["topics"] = []
    try:
        d["score_breakdown"] = json.loads(d.pop("score_breakdown_json", "{}"))
    except json.JSONDecodeError:
        d["score_breakdown"] = {}
    try:
        d["docs"] = json.loads(d.pop("docs_json", "{}"))
    except json.JSONDecodeError:
        d["docs"] = {}
    return d


def _sanitize_fts_query(raw: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_\-\u0400-\u04FF\u4E00-\u9FFF]+", raw.strip())
    if not tokens:
        return ""
    return " AND ".join(f'"{t}"*' for t in tokens[:8])


class CatalogDB:
    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)

    async def connect(self) -> aiosqlite.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(self.db_path)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL;")
        await conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    async def init_db(self) -> None:
        schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
        conn = await self.connect()
        try:
            await conn.executescript(schema_sql)
            cur = await conn.execute("PRAGMA table_info(repositories)")
            cols = {row["name"] for row in await cur.fetchall()}
            migrations = [
                ("readme_text", "TEXT NOT NULL DEFAULT ''"),
                ("docs_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("has_tests", "INTEGER NOT NULL DEFAULT 0"),
                ("has_manifest", "INTEGER NOT NULL DEFAULT 0"),
                ("total_commits", "INTEGER NOT NULL DEFAULT 0"),
                ("disk_usage_kb", "INTEGER NOT NULL DEFAULT 0"),
                ("open_issues", "INTEGER NOT NULL DEFAULT 0"),
                ("open_prs", "INTEGER NOT NULL DEFAULT 0"),
                ("created_at", "TEXT NOT NULL DEFAULT ''"),
                ("ai_score", "REAL DEFAULT NULL"),
                ("ai_category", "TEXT NOT NULL DEFAULT ''"),
                ("ai_summary_ru", "TEXT NOT NULL DEFAULT ''"),
                ("ai_is_spam", "INTEGER NOT NULL DEFAULT 0"),
                ("ai_analyzed_at", "TEXT NOT NULL DEFAULT ''"),
                ("combined_score", "REAL NOT NULL DEFAULT 0.0"),
            ]
            for col_name, col_def in migrations:
                if col_name not in cols:
                    await conn.execute(
                        f"ALTER TABLE repositories ADD COLUMN {col_name} {col_def}"
                    )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_repos_combined ON repositories(combined_score DESC, quality_score DESC)"
            )
            await conn.execute(
                """
                UPDATE repositories
                SET combined_score = quality_score
                WHERE ai_analyzed_at = '' AND combined_score = 0.0 AND quality_score > 0.0
                """
            )
            await conn.commit()
        finally:
            await conn.close()

    async def _filter_recently_checked(
        self, conn: aiosqlite.Connection, names: list[str], ttl_days: int
    ) -> set[str]:
        if ttl_days <= 0 or not names:
            return set()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=ttl_days)).isoformat()
        skip: set[str] = set()
        for i in range(0, len(names), 400):
            chunk = names[i : i + 400]
            placeholders = ",".join("?" for _ in chunk)
            for table, col in (("checked_repos", "checked_at"), ("repositories", "indexed_at")):
                cur = await conn.execute(
                    f"SELECT full_name FROM {table} WHERE {col} >= ? AND full_name IN ({placeholders})",
                    [cutoff, *chunk],
                )
                for row in await cur.fetchall():
                    skip.add(row["full_name"])
        return skip

    async def mark_checked(self, full_names: list[str]) -> None:
        if not full_names:
            return
        now = datetime.now(timezone.utc).isoformat()
        conn = await self.connect()
        try:
            await conn.executemany(
                """
                INSERT INTO checked_repos (full_name, checked_at)
                VALUES (?, ?)
                ON CONFLICT(full_name) DO UPDATE SET checked_at = excluded.checked_at
                """,
                [(n.strip(), now) for n in full_names if "/" in n],
            )
            await conn.commit()
        finally:
            await conn.close()

    async def enqueue_candidates(
        self,
        full_names: list[str],
        source: str = "gharchive",
        priority: int = 0,
        ttl_days: int = 14,
    ) -> int:
        clean = [name.strip() for name in full_names if "/" in name]
        if not clean:
            return 0
        now = datetime.now(timezone.utc).isoformat()
        conn = await self.connect()
        try:
            skip = await self._filter_recently_checked(conn, clean, ttl_days)
            to_insert = [n for n in clean if n not in skip]
            if not to_insert:
                return 0
            before = conn.total_changes
            await conn.executemany(
                """
                INSERT INTO ingestion_queue (full_name, source, priority, attempts, created_at)
                VALUES (?, ?, ?, 0, ?)
                ON CONFLICT(full_name) DO UPDATE SET
                    priority = MAX(ingestion_queue.priority, excluded.priority)
                """,
                [(name, source, priority, now) for name in to_insert],
            )
            await conn.commit()
            return conn.total_changes - before
        finally:
            await conn.close()

    async def pop_candidates(self, limit: int = 40) -> list[str]:
        conn = await self.connect()
        try:
            cursor = await conn.execute(
                """
                SELECT full_name FROM ingestion_queue
                ORDER BY priority DESC, created_at ASC
                LIMIT ?
                """,
                (limit,),
            )
            rows = await cursor.fetchall()
            names = [r["full_name"] for r in rows]
            if names:
                placeholders = ",".join("?" for _ in names)
                await conn.execute(
                    f"DELETE FROM ingestion_queue WHERE full_name IN ({placeholders})",
                    names,
                )
                await conn.commit()
            return names
        finally:
            await conn.close()

    async def upsert_repository(self, record: RepositoryRecord) -> None:
        row = record.to_row()
        conn = await self.connect()
        try:
            await conn.execute(
                """
                INSERT INTO repositories (
                    full_name, owner, name, description, homepage_url, language,
                    license_spdx, stars, forks_count, is_fork, parent_full_name,
                    parent_pushed_at, commits_ahead, upstream_abandoned,
                    readme_length, readme_excerpt, readme_text, docs_json,
                    has_releases, latest_release_tag,
                    has_ci, has_tests, has_manifest, total_commits, disk_usage_kb,
                    open_issues, open_prs, created_at,
                    topics_json, score_breakdown_json, quality_score, combined_score,
                    pushed_at, indexed_at
                ) VALUES (
                    :full_name, :owner, :name, :description, :homepage_url, :language,
                    :license_spdx, :stars, :forks_count, :is_fork, :parent_full_name,
                    :parent_pushed_at, :commits_ahead, :upstream_abandoned,
                    :readme_length, :readme_excerpt, :readme_text, :docs_json,
                    :has_releases, :latest_release_tag,
                    :has_ci, :has_tests, :has_manifest, :total_commits, :disk_usage_kb,
                    :open_issues, :open_prs, :created_at,
                    :topics_json, :score_breakdown_json, :quality_score, :combined_score,
                    :pushed_at, :indexed_at
                )
                ON CONFLICT(full_name) DO UPDATE SET
                    description = excluded.description,
                    homepage_url = excluded.homepage_url,
                    language = excluded.language,
                    license_spdx = excluded.license_spdx,
                    stars = excluded.stars,
                    forks_count = excluded.forks_count,
                    is_fork = excluded.is_fork,
                    parent_full_name = excluded.parent_full_name,
                    parent_pushed_at = excluded.parent_pushed_at,
                    commits_ahead = excluded.commits_ahead,
                    upstream_abandoned = excluded.upstream_abandoned,
                    readme_length = excluded.readme_length,
                    readme_excerpt = excluded.readme_excerpt,
                    readme_text = excluded.readme_text,
                    docs_json = excluded.docs_json,
                    has_releases = excluded.has_releases,
                    latest_release_tag = excluded.latest_release_tag,
                    has_ci = excluded.has_ci,
                    has_tests = excluded.has_tests,
                    has_manifest = excluded.has_manifest,
                    total_commits = excluded.total_commits,
                    disk_usage_kb = excluded.disk_usage_kb,
                    open_issues = excluded.open_issues,
                    open_prs = excluded.open_prs,
                    created_at = excluded.created_at,
                    topics_json = excluded.topics_json,
                    score_breakdown_json = excluded.score_breakdown_json,
                    quality_score = excluded.quality_score,
                    combined_score = CASE
                        WHEN repositories.ai_analyzed_at = '' THEN excluded.quality_score
                        ELSE repositories.combined_score
                    END,
                    pushed_at = excluded.pushed_at,
                    indexed_at = excluded.indexed_at
                """,
                row,
            )
            await conn.commit()
        finally:
            await conn.close()

    async def get_repository(self, owner: str, name: str) -> dict[str, Any] | None:
        full_name = f"{owner}/{name}"
        conn = await self.connect()
        try:
            cursor = await conn.execute(
                "SELECT * FROM repositories WHERE LOWER(full_name) = LOWER(?)",
                (full_name,),
            )
            row = await cursor.fetchone()
            return _row_to_dict(row) if row else None
        finally:
            await conn.close()

    async def search_repositories(
        self,
        *,
        q: str = "",
        repo_type: str = "all",
        max_stars: int | None = None,
        min_score: float = 0.0,
        language: str = "",
        topic: str = "",
        category: str = "",
        ai_only: bool = False,
        has_releases: bool = False,
        upstream_abandoned: bool = False,
        limit: int = 24,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        where: list[str] = ["r.quality_score >= ?"]
        params: list[Any] = [min_score]

        fts_query = _sanitize_fts_query(q)
        from_clause = "repositories r"
        if fts_query:
            from_clause = (
                "repositories r JOIN repositories_fts fts ON fts.rowid = r.id"
            )
            where.append("repositories_fts MATCH ?")
            params.append(fts_query)

        if repo_type == "fork":
            where.append("r.is_fork = 1")
        elif repo_type == "original":
            where.append("r.is_fork = 0")

        if max_stars is not None:
            where.append("r.stars <= ?")
            params.append(max_stars)

        if language:
            where.append("LOWER(r.language) = LOWER(?)")
            params.append(language.strip())

        if topic:
            where.append("LOWER(r.topics_json) LIKE LOWER(?)")
            params.append(f'%"{topic.strip()}"%')

        if category:
            where.append("LOWER(r.ai_category) = LOWER(?)")
            params.append(category.strip())

        if ai_only:
            where.append("r.ai_analyzed_at != ''")

        if has_releases:
            where.append("r.has_releases = 1")

        if upstream_abandoned:
            where.append("r.upstream_abandoned = 1")

        where_sql = " AND ".join(where)
        conn = await self.connect()
        try:
            count_cur = await conn.execute(
                f"SELECT COUNT(*) AS cnt FROM {from_clause} WHERE {where_sql}",
                params,
            )
            total = (await count_cur.fetchone())["cnt"]

            order_sql = "r.combined_score DESC, r.quality_score DESC, r.pushed_at DESC"
            data_cur = await conn.execute(
                f"""
                SELECT r.* FROM {from_clause}
                WHERE {where_sql}
                ORDER BY {order_sql}
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            )
            rows = await data_cur.fetchall()
            return [_row_to_dict(r) for r in rows], total
        finally:
            await conn.close()

    async def list_topics(self, limit: int = 30) -> list[tuple[str, int]]:
        conn = await self.connect()
        try:
            cur = await conn.execute("SELECT topics_json FROM repositories")
            rows = await cur.fetchall()
            counts: Counter[str] = Counter()
            for row in rows:
                try:
                    for t in json.loads(row["topics_json"]):
                        if t:
                            counts[t.lower()] += 1
                except json.JSONDecodeError:
                    continue
            return counts.most_common(limit)
        finally:
            await conn.close()

    async def list_all_slugs(self) -> list[tuple[str, str]]:
        conn = await self.connect()
        try:
            cur = await conn.execute(
                "SELECT full_name, indexed_at FROM repositories ORDER BY quality_score DESC"
            )
            rows = await cur.fetchall()
            return [(r["full_name"], r["indexed_at"][:10]) for r in rows]
        finally:
            await conn.close()

    async def get_stats(self) -> dict[str, int]:
        conn = await self.connect()
        try:
            cur = await conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN stars <= 50 THEN 1 ELSE 0 END) AS hidden_gems,
                    SUM(CASE WHEN is_fork = 1 THEN 1 ELSE 0 END) AS living_forks,
                    SUM(CASE WHEN upstream_abandoned = 1 THEN 1 ELSE 0 END) AS abandoned_upstream_forks,
                    SUM(CASE WHEN ai_analyzed_at != '' THEN 1 ELSE 0 END) AS ai_analyzed
                FROM repositories
                """
            )
            row = await cur.fetchone()
            q_cur = await conn.execute("SELECT COUNT(*) AS cnt FROM ingestion_queue")
            q_row = await q_cur.fetchone()
            return {
                "total": row["total"] or 0,
                "hidden_gems": row["hidden_gems"] or 0,
                "living_forks": row["living_forks"] or 0,
                "abandoned_upstream_forks": row["abandoned_upstream_forks"] or 0,
                "ai_analyzed": row["ai_analyzed"] or 0,
                "queue_size": q_row["cnt"] or 0,
            }
        finally:
            await conn.close()

    async def next_unanalyzed_repo(self, min_quality_score: float = 0.0) -> dict[str, Any] | None:
        conn = await self.connect()
        try:
            cur = await conn.execute(
                """
                SELECT * FROM repositories
                WHERE ai_analyzed_at = '' AND quality_score >= ?
                ORDER BY quality_score DESC, pushed_at DESC
                LIMIT 1
                """,
                (min_quality_score,),
            )
            row = await cur.fetchone()
            return _row_to_dict(row) if row else None
        finally:
            await conn.close()

    async def save_ai_analysis(
        self,
        full_name: str,
        *,
        ai_score: float,
        category: str,
        is_spam: bool,
        summary_ru: str,
        ai_weight: float = 0.50,
    ) -> float:
        now = datetime.now(timezone.utc).isoformat()
        conn = await self.connect()
        try:
            cur = await conn.execute(
                "SELECT quality_score FROM repositories WHERE full_name = ?",
                (full_name,),
            )
            row = await cur.fetchone()
            if not row:
                return 0.0
            q_score = float(row["quality_score"] or 0.0)
            if is_spam:
                combined = 0.0
            else:
                w = max(0.0, min(1.0, ai_weight))
                combined = round((1.0 - w) * q_score + w * (ai_score * 10.0), 1)
            await conn.execute(
                """
                UPDATE repositories
                SET ai_score = ?,
                    ai_category = ?,
                    ai_is_spam = ?,
                    ai_summary_ru = ?,
                    ai_analyzed_at = ?,
                    combined_score = ?
                WHERE full_name = ?
                """,
                (ai_score, category, int(is_spam), summary_ru, now, combined, full_name),
            )
            await conn.commit()
            return combined
        finally:
            await conn.close()

    async def enqueue_prioritized_candidates(
        self,
        candidates: list[tuple[str, int]],
        source: str = "backfill",
        ttl_days: int = 14,
    ) -> int:
        clean = [(name.strip(), prio) for name, prio in candidates if "/" in name]
        if not clean:
            return 0
        now = datetime.now(timezone.utc).isoformat()
        conn = await self.connect()
        try:
            skip = await self._filter_recently_checked(
                conn, [n for n, _ in clean], ttl_days
            )
            to_insert = [(n, p) for n, p in clean if n not in skip]
            if not to_insert:
                return 0
            before = conn.total_changes
            await conn.executemany(
                """
                INSERT INTO ingestion_queue (full_name, source, priority, attempts, created_at)
                VALUES (?, ?, ?, 0, ?)
                ON CONFLICT(full_name) DO UPDATE SET
                    priority = MAX(ingestion_queue.priority, excluded.priority)
                """,
                [(name, source, prio, now) for name, prio in to_insert],
            )
            await conn.commit()
            return conn.total_changes - before
        finally:
            await conn.close()

    async def init_backfill_grid(
        self, days: int = 180, end_dt: datetime | None = None
    ) -> int:
        """Populate days x 24h calendar slots (idempotent)."""
        anchor = (end_dt or datetime.now(timezone.utc)).astimezone(timezone.utc)
        end_hour = anchor.replace(minute=0, second=0, microsecond=0) - timedelta(hours=3)
        total_hours = max(1, days) * 24
        rows: list[tuple[str, str, int]] = []
        for offset in range(total_hours):
            slot_dt = end_hour - timedelta(hours=offset)
            hour_key = f"{slot_dt:%Y-%m-%d}-{slot_dt.hour}"
            day_date = f"{slot_dt:%Y-%m-%d}"
            rows.append((hour_key, day_date, slot_dt.hour))

        conn = await self.connect()
        try:
            before = conn.total_changes
            await conn.executemany(
                """
                INSERT OR IGNORE INTO backfill_grid (hour_key, day_date, hour_utc, status)
                VALUES (?, ?, ?, 'pending')
                """,
                rows,
            )
            await conn.commit()
            return conn.total_changes - before
        finally:
            await conn.close()

    async def pick_random_pending_slot(
        self, preferred_hour_key: str | None = None
    ) -> dict[str, Any] | None:
        """Atomically pick one pending slot (preferred or random) and mark it in_progress."""
        conn = await self.connect()
        try:
            row = None
            if preferred_hour_key:
                cur = await conn.execute(
                    """
                    SELECT hour_key, day_date, hour_utc, attempts
                    FROM backfill_grid
                    WHERE hour_key = ? AND status = 'pending'
                    LIMIT 1
                    """,
                    (preferred_hour_key,),
                )
                row = await cur.fetchone()
            if not row:
                cur = await conn.execute(
                    """
                    SELECT hour_key, day_date, hour_utc, attempts
                    FROM backfill_grid
                    WHERE status = 'pending'
                    ORDER BY RANDOM()
                    LIMIT 1
                    """
                )
                row = await cur.fetchone()
            if not row:
                return None
            await conn.execute(
                """
                UPDATE backfill_grid
                SET status = 'in_progress', attempts = attempts + 1
                WHERE hour_key = ?
                """,
                (row["hour_key"],),
            )
            await conn.commit()
            return dict(row)
        finally:
            await conn.close()

    async def peek_random_pending_slot(self) -> str:
        """Preview one random pending hour_key without locking it."""
        conn = await self.connect()
        try:
            cur = await conn.execute(
                "SELECT hour_key FROM backfill_grid WHERE status = 'pending' ORDER BY RANDOM() LIMIT 1"
            )
            row = await cur.fetchone()
            return row["hour_key"] if row else ""
        finally:
            await conn.close()

    async def mark_backfill_slot(
        self,
        hour_key: str,
        status: str,
        candidates_found: int = 0,
        candidates_queued: int = 0,
        last_error: str = "",
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        conn = await self.connect()
        try:
            await conn.execute(
                """
                UPDATE backfill_grid
                SET status = ?,
                    candidates_found = ?,
                    candidates_queued = ?,
                    last_error = ?,
                    processed_at = ?
                WHERE hour_key = ?
                """,
                (status, candidates_found, candidates_queued, last_error, now, hour_key),
            )
            await conn.commit()
        finally:
            await conn.close()

    async def get_backfill_calendar(self) -> dict[str, Any]:
        """Return summary counts and day-by-24h matrix for UI calendar."""
        conn = await self.connect()
        try:
            summary_cur = await conn.execute(
                """
                SELECT
                    COUNT(*) AS total_slots,
                    SUM(CASE WHEN status = 'done' THEN 1 ELSE 0 END) AS done,
                    SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending,
                    SUM(CASE WHEN status = 'in_progress' THEN 1 ELSE 0 END) AS in_progress,
                    SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                    SUM(candidates_found) AS total_candidates_found,
                    SUM(candidates_queued) AS total_candidates_queued
                FROM backfill_grid
                """
            )
            s = dict(await summary_cur.fetchone())
            total = s["total_slots"] or 0
            done = s["done"] or 0
            s["done"] = done
            s["pending"] = s["pending"] or 0
            s["in_progress"] = s["in_progress"] or 0
            s["failed"] = s["failed"] or 0
            s["total_candidates_found"] = s["total_candidates_found"] or 0
            s["total_candidates_queued"] = s["total_candidates_queued"] or 0
            s["percent_done"] = round((done / total) * 100, 2) if total else 0.0

            cur = await conn.execute(
                """
                SELECT hour_key, day_date, hour_utc, status, candidates_found, candidates_queued
                FROM backfill_grid
                ORDER BY day_date DESC, hour_utc ASC
                """
            )
            rows = await cur.fetchall()
            days_map: dict[str, list[dict[str, Any]]] = {}
            for r in rows:
                days_map.setdefault(r["day_date"], []).append(dict(r))

            calendar = [
                {"day": day, "hours": hours} for day, hours in days_map.items()
            ]
            return {"summary": s, "days": calendar}
        finally:
            await conn.close()

    async def rescore_all(self) -> int:
        """Recompute continuous quality_score for all stored repositories offline."""
        from catalog.scoring.quality import RepoSignals, compute_quality_score

        conn = await self.connect()
        try:
            cur = await conn.execute("SELECT * FROM repositories")
            rows = await cur.fetchall()
            updates: list[tuple[float, str, int, int]] = []
            for row in rows:
                d = _row_to_dict(row)
                res = compute_quality_score(
                    RepoSignals(
                        readme_text=d.get("readme_text") or d.get("readme_excerpt") or "",
                        readme_length_override=int(d.get("readme_length") or 0),
                        description=d.get("description") or "",
                        topics=d.get("topics") or [],
                        license_spdx=d.get("license_spdx") or "",
                        has_releases=bool(d.get("has_releases")),
                        has_ci=bool(d.get("has_ci")),
                        has_tests=bool(d.get("has_tests")),
                        has_manifest=bool(d.get("has_manifest")),
                        total_commits=int(d.get("total_commits") or 0),
                        disk_usage_kb=int(d.get("disk_usage_kb") or 0),
                        open_issues=int(d.get("open_issues") or 0),
                        open_prs=int(d.get("open_prs") or 0),
                        created_at=d.get("created_at") or "",
                        is_fork=bool(d.get("is_fork")),
                        commits_ahead=int(d.get("commits_ahead") or 0),
                        pushed_at=d.get("pushed_at") or "",
                        parent_pushed_at=d.get("parent_pushed_at") or "",
                    )
                )
                updates.append(
                    (
                        res.score,
                        json.dumps(res.breakdown, ensure_ascii=False),
                        int(res.upstream_abandoned),
                        d["id"],
                    )
                )
            await conn.executemany(
                """
                UPDATE repositories
                SET quality_score = ?, score_breakdown_json = ?, upstream_abandoned = ?
                WHERE id = ?
                """,
                updates,
            )
            await conn.commit()
            return len(updates)
        finally:
            await conn.close()

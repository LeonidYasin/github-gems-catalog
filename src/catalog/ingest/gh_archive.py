"""Stream and filter candidate repositories from GH Archive hourly dumps."""

from __future__ import annotations

import gzip
import io
import json
from datetime import datetime, timezone
from typing import Iterable

import httpx

BOT_SUBSTRINGS = ("[bot]", "dependabot", "renovate", "github-actions")


def is_bot_actor(login: str) -> bool:
    low = login.lower()
    return any(b in low for b in BOT_SUBSTRINGS)


def extract_prioritized_candidates_from_lines(
    lines: Iterable[str],
) -> list[tuple[str, int]]:
    """Extract (owner/repo, priority) pairs: Release=10, multi-commit Push=5, single Push=1."""
    best_prio: dict[str, int] = {}

    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            ev = json.loads(raw)
        except json.JSONDecodeError:
            continue

        ev_type = ev.get("type", "")
        if ev_type not in {"PushEvent", "ReleaseEvent", "CreateEvent"}:
            continue

        actor_login = (ev.get("actor") or {}).get("login", "")
        if is_bot_actor(actor_login):
            continue

        payload = ev.get("payload") or {}
        if ev_type == "ReleaseEvent":
            prio = 10
        elif ev_type == "CreateEvent":
            ref_type = payload.get("ref_type")
            if ref_type == "tag":
                prio = 8
            elif ref_type == "repository":
                prio = 3
            else:
                continue
        else:
            size = payload.get("size")
            if size is not None:
                if size < 1:
                    continue
                prio = 5 if size >= 2 else 1
            else:
                head = payload.get("head") or ""
                before = payload.get("before") or ""
                if not head or head == before or set(head) == {"0"}:
                    continue
                prio = 2

        repo_name = (ev.get("repo") or {}).get("name", "")
        if "/" not in repo_name:
            continue
        if prio > best_prio.get(repo_name, 0):
            best_prio[repo_name] = prio

    return list(best_prio.items())


def extract_candidates_from_lines(lines: Iterable[str]) -> list[str]:
    """Filter NDJSON GH Archive event lines into deduplicated owner/repo names."""
    return [name for name, _ in extract_prioritized_candidates_from_lines(lines)]


def gharchive_url_for_hour(dt: datetime) -> str:
    utc = dt.astimezone(timezone.utc)
    return f"https://data.gharchive.org/{utc:%Y-%m-%d}-{utc.hour}.json.gz"


async def fetch_gharchive_hour(
    dt: datetime,
    client: httpx.AsyncClient | None = None,
) -> list[str]:
    """Download and parse a single GH Archive hourly dump."""
    url = gharchive_url_for_hour(dt)
    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=60.0, follow_redirects=True)
    try:
        resp = await client.get(url)
        resp.raise_for_status()
        with gzip.GzipFile(fileobj=io.BytesIO(resp.content)) as gz:
            text_stream = io.TextIOWrapper(gz, encoding="utf-8", errors="replace")
            return extract_candidates_from_lines(text_stream)
    finally:
        if owns_client:
            await client.aclose()

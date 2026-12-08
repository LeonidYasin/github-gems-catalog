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


def extract_candidates_from_lines(lines: Iterable[str]) -> list[str]:
    """Filter NDJSON GH Archive event lines into deduplicated owner/repo names."""
    seen: set[str] = set()
    ordered: list[str] = []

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
        if ev_type == "PushEvent" and (payload.get("size") or 0) < 1:
            continue
        if ev_type == "CreateEvent" and payload.get("ref_type") not in {"repository", "tag"}:
            continue

        repo_name = (ev.get("repo") or {}).get("name", "")
        if "/" not in repo_name or repo_name in seen:
            continue

        seen.add(repo_name)
        ordered.append(repo_name)

    return ordered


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

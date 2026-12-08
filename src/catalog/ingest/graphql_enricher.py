"""Batch-enrich repositories via GitHub GraphQL API (with REST fallback for single /submit)."""

from __future__ import annotations

import asyncio
import base64
import re
from datetime import datetime, timezone
from typing import Any

import httpx

from catalog.db.repo import RepositoryRecord
from catalog.scoring.quality import (
    RepoSignals,
    build_readme_excerpt,
    compute_quality_score,
)

GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"
GITHUB_REST_URL = "https://api.github.com"

LAST_RATE_LIMIT: dict[str, Any] = {
    "limit": 5000,
    "remaining": 5000,
    "used": 0,
    "used_pct": 0.0,
    "reset_at": "",
}


def _update_rate_limit(headers: httpx.Headers) -> None:
    try:
        limit = int(headers.get("x-ratelimit-limit") or LAST_RATE_LIMIT["limit"])
        remaining = int(headers.get("x-ratelimit-remaining") or LAST_RATE_LIMIT["remaining"])
        used_raw = headers.get("x-ratelimit-used")
        used = int(used_raw) if used_raw is not None else max(0, limit - remaining)
        reset_ts = headers.get("x-ratelimit-reset")
        reset_at = (
            datetime.fromtimestamp(int(reset_ts), tz=timezone.utc).isoformat()
            if reset_ts
            else LAST_RATE_LIMIT["reset_at"]
        )
        LAST_RATE_LIMIT.update(
            {
                "limit": limit,
                "remaining": remaining,
                "used": used,
                "used_pct": round((used / limit) * 100, 1) if limit > 0 else 0.0,
                "reset_at": reset_at,
            }
        )
    except (ValueError, TypeError):
        pass

_REPO_FIELDS = """
    nameWithOwner
    name
    owner { login }
    description
    homepageUrl
    isArchived
    isDisabled
    isFork
    stargazerCount
    forkCount
    createdAt
    pushedAt
    diskUsage
    issues(states: OPEN) { totalCount }
    pullRequests(states: OPEN) { totalCount }
    defaultBranchRef {
      name
      target {
        ... on Commit {
          history(first: 1) { totalCount }
        }
      }
    }
    parent {
      nameWithOwner
      pushedAt
      defaultBranchRef { name }
    }
    licenseInfo { spdxId }
    primaryLanguage { name }
    repositoryTopics(first: 10) {
      nodes { topic { name } }
    }
    releases(first: 1, orderBy: {field: CREATED_AT, direction: DESC}) {
      totalCount
      nodes { tagName }
    }
    readmeMd: object(expression: "HEAD:README.md") {
      ... on Blob { byteSize text }
    }
    readmeLower: object(expression: "HEAD:readme.md") {
      ... on Blob { byteSize text }
    }
    changelogMd: object(expression: "HEAD:CHANGELOG.md") {
      ... on Blob { text }
    }
    contributingMd: object(expression: "HEAD:CONTRIBUTING.md") {
      ... on Blob { text }
    }
    rootTree: object(expression: "HEAD:") {
      ... on Tree {
        entries { name type }
      }
    }
    workflows: object(expression: "HEAD:.github/workflows") { id }
"""


def parse_github_repo_slug(raw_input: str) -> tuple[str, str] | None:
    """Parse 'owner/name' or 'https://github.com/owner/name(.git)' into (owner, name)."""
    cleaned = raw_input.strip().rstrip("/")
    m = re.match(
        r"^(?:https?://github\.com/)?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?$",
        cleaned,
    )
    if not m:
        return None
    return m.group(1), m.group(2)


def build_batch_query(repos: list[tuple[str, str]]) -> str:
    """Build an aliased GraphQL query for up to N repositories."""
    parts = ["query {"]
    for idx, (owner, name) in enumerate(repos):
        safe_owner = owner.replace('"', "")
        safe_name = name.replace('"', "")
        parts.append(
            f'  r{idx}: repository(owner: "{safe_owner}", name: "{safe_name}") {{\n{_REPO_FIELDS}\n  }}'
        )
    parts.append("}")
    return "\n".join(parts)


def node_to_record(node: dict[str, Any], commits_ahead: int = 0) -> RepositoryRecord | None:
    """Convert a GraphQL repository node into a scored RepositoryRecord."""
    if not node or not node.get("nameWithOwner"):
        return None

    readme_blob = node.get("readmeMd") or node.get("readmeLower") or {}
    readme_text = readme_blob.get("text") or ""

    docs: dict[str, str] = {}
    for doc_key, field_name in (
        ("CHANGELOG.md", "changelogMd"),
        ("CONTRIBUTING.md", "contributingMd"),
    ):
        blob = node.get(field_name) or {}
        if blob.get("text"):
            docs[doc_key] = blob["text"]

    topics = [
        n["topic"]["name"]
        for n in ((node.get("repositoryTopics") or {}).get("nodes") or [])
        if n and n.get("topic")
    ]
    releases_info = node.get("releases") or {}
    release_nodes = releases_info.get("nodes") or []
    has_releases = (releases_info.get("totalCount") or 0) > 0
    latest_tag = release_nodes[0]["tagName"] if release_nodes else ""

    parent = node.get("parent") or {}
    license_info = node.get("licenseInfo") or {}
    lang_info = node.get("primaryLanguage") or {}

    root_entries = ((node.get("rootTree") or {}).get("entries") or [])
    entry_names = {e["name"].lower() for e in root_entries if e and e.get("name")}
    has_tests = bool(
        entry_names
        & {"tests", "test", "spec", "specs", "__tests__", "pytest.ini", "vitest.config.ts"}
    )
    has_manifest = bool(
        entry_names
        & {
            "pyproject.toml",
            "setup.py",
            "package.json",
            "cargo.toml",
            "go.mod",
            "build.gradle",
            "build.gradle.kts",
            "pom.xml",
            "cmakelists.txt",
            "makefile",
            "dockerfile",
            "pubspec.yaml",
            "composer.json",
            "gemfile",
        }
    )
    total_commits = int(
        (((node.get("defaultBranchRef") or {}).get("target") or {}).get("history") or {}).get(
            "totalCount"
        )
        or 0
    )
    disk_usage_kb = int(node.get("diskUsage") or 0)
    open_issues = int((node.get("issues") or {}).get("totalCount") or 0)
    open_prs = int((node.get("pullRequests") or {}).get("totalCount") or 0)
    created_at = node.get("createdAt") or ""

    signals = RepoSignals(
        is_archived=bool(node.get("isArchived")),
        is_disabled=bool(node.get("isDisabled")),
        readme_text=readme_text,
        description=node.get("description") or "",
        topics=topics,
        license_spdx=license_info.get("spdxId") or "",
        has_releases=has_releases,
        has_ci=bool(node.get("workflows")),
        has_tests=has_tests,
        has_manifest=has_manifest,
        total_commits=total_commits,
        disk_usage_kb=disk_usage_kb,
        open_issues=open_issues,
        open_prs=open_prs,
        created_at=created_at,
        is_fork=bool(node.get("isFork")),
        commits_ahead=commits_ahead,
        pushed_at=node.get("pushedAt") or "",
        parent_pushed_at=parent.get("pushedAt") or "",
    )
    score_res = compute_quality_score(signals)

    return RepositoryRecord(
        full_name=node["nameWithOwner"],
        owner=(node.get("owner") or {}).get("login", ""),
        name=node.get("name", ""),
        description=signals.description,
        homepage_url=node.get("homepageUrl") or "",
        language=lang_info.get("name") or "",
        license_spdx=signals.license_spdx,
        stars=int(node.get("stargazerCount") or 0),
        forks_count=int(node.get("forkCount") or 0),
        is_fork=signals.is_fork,
        parent_full_name=parent.get("nameWithOwner") or "",
        parent_pushed_at=signals.parent_pushed_at,
        commits_ahead=commits_ahead,
        upstream_abandoned=score_res.upstream_abandoned,
        readme_length=len(readme_text.strip()),
        readme_excerpt=build_readme_excerpt(readme_text),
        readme_text=readme_text,
        docs=docs,
        has_releases=has_releases,
        latest_release_tag=latest_tag,
        has_ci=signals.has_ci,
        has_tests=has_tests,
        has_manifest=has_manifest,
        total_commits=total_commits,
        disk_usage_kb=disk_usage_kb,
        open_issues=open_issues,
        open_prs=open_prs,
        created_at=created_at,
        topics=topics,
        score_breakdown=score_res.breakdown,
        quality_score=score_res.score,
        pushed_at=signals.pushed_at,
    )


async def fetch_fork_ahead_by(
    client: httpx.AsyncClient,
    parent_full_name: str,
    parent_branch: str,
    fork_owner: str,
    fork_branch: str,
    headers: dict[str, str],
) -> int:
    """Query GitHub compare API to count commits ahead of upstream."""
    if not (parent_full_name and parent_branch and fork_owner and fork_branch):
        return 0
    url = (
        f"{GITHUB_REST_URL}/repos/{parent_full_name}/compare/"
        f"{parent_branch}...{fork_owner}:{fork_branch}"
    )
    try:
        resp = await client.get(url, headers=headers)
        if resp.status_code != 200:
            return 0
        return int(resp.json().get("ahead_by") or 0)
    except httpx.HTTPError:
        return 0


async def enrich_batch(
    full_names: list[str],
    token: str = "",
    client: httpx.AsyncClient | None = None,
) -> list[RepositoryRecord]:
    """Enrich a list of owner/repo slugs via GraphQL (or REST fallback if no token)."""
    slugs = [s for name in full_names if (s := parse_github_repo_slug(name))]
    if not slugs:
        return []

    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=20.0)

    try:
        if not token:
            results: list[RepositoryRecord] = []
            for owner, name in slugs:
                rec = await _enrich_single_rest(client, owner, name, headers)
                if rec is not None:
                    results.append(rec)
            return results

        return await _enrich_graphql_slugs(client, slugs, headers)
    finally:
        if owns_client:
            await client.aclose()


async def _enrich_graphql_slugs(
    client: httpx.AsyncClient,
    slugs: list[tuple[str, str]],
    headers: dict[str, str],
) -> list[RepositoryRecord]:
    """Query GraphQL for slugs, bisecting on malformed/5xx payloads."""
    if not slugs:
        return []

    query = build_batch_query(slugs)
    try:
        resp = await client.post(
            GITHUB_GRAPHQL_URL, json={"query": query}, headers=headers
        )
        if resp.status_code in {502, 503, 504} and len(slugs) == 1:
            await asyncio.sleep(1.0)
            resp = await client.post(
                GITHUB_GRAPHQL_URL, json={"query": query}, headers=headers
            )
        _update_rate_limit(resp.headers)
        resp.raise_for_status()
        payload = resp.json()
    except (ValueError, httpx.HTTPError):
        if len(slugs) > 1:
            mid = len(slugs) // 2
            left = await _enrich_graphql_slugs(client, slugs[:mid], headers)
            right = await _enrich_graphql_slugs(client, slugs[mid:], headers)
            return [*left, *right]
        return []

    data = payload.get("data") or {}
    nodes_with_forks: list[tuple[dict[str, Any], asyncio.Task[int] | None]] = []
    for idx in range(len(slugs)):
        node = data.get(f"r{idx}")
        if not node:
            continue
        fork_task = None
        if node.get("isFork") and node.get("parent"):
            parent = node["parent"]
            fork_task = asyncio.create_task(
                fetch_fork_ahead_by(
                    client,
                    parent.get("nameWithOwner", ""),
                    (parent.get("defaultBranchRef") or {}).get("name", ""),
                    (node.get("owner") or {}).get("login", ""),
                    (node.get("defaultBranchRef") or {}).get("name", ""),
                    headers,
                )
            )
        nodes_with_forks.append((node, fork_task))

    records: list[RepositoryRecord] = []
    for node, fork_task in nodes_with_forks:
        ahead_by = await fork_task if fork_task is not None else 0
        rec = node_to_record(node, commits_ahead=ahead_by)
        if rec is not None:
            records.append(rec)
    return records


async def _enrich_single_rest(
    client: httpx.AsyncClient,
    owner: str,
    name: str,
    headers: dict[str, str],
) -> RepositoryRecord | None:
    """Unauthenticated REST fallback for manual /submit without GITHUB_TOKEN."""
    repo_resp = await client.get(f"{GITHUB_REST_URL}/repos/{owner}/{name}", headers=headers)
    _update_rate_limit(repo_resp.headers)
    if repo_resp.status_code != 200:
        return None
    r = repo_resp.json()

    readme_text = ""
    rm_resp = await client.get(
        f"{GITHUB_REST_URL}/repos/{owner}/{name}/readme", headers=headers
    )
    if rm_resp.status_code == 200:
        content_b64 = rm_resp.json().get("content", "")
        if content_b64:
            readme_text = base64.b64decode(content_b64).decode("utf-8", errors="replace")

    rel_resp = await client.get(
        f"{GITHUB_REST_URL}/repos/{owner}/{name}/releases?per_page=1", headers=headers
    )
    releases = rel_resp.json() if rel_resp.status_code == 200 else []

    wf_resp = await client.get(
        f"{GITHUB_REST_URL}/repos/{owner}/{name}/contents/.github/workflows",
        headers=headers,
    )
    has_ci = wf_resp.status_code == 200

    parent = r.get("parent") or {}
    ahead_by = 0
    if r.get("fork") and parent:
        ahead_by = await fetch_fork_ahead_by(
            client,
            parent.get("full_name", ""),
            parent.get("default_branch", ""),
            (r.get("owner") or {}).get("login", ""),
            r.get("default_branch", ""),
            headers,
        )

    signals = RepoSignals(
        is_archived=bool(r.get("archived")),
        is_disabled=bool(r.get("disabled")),
        readme_text=readme_text,
        description=r.get("description") or "",
        topics=r.get("topics") or [],
        license_spdx=((r.get("license") or {}).get("spdx_id") or ""),
        has_releases=bool(releases),
        has_ci=has_ci,
        is_fork=bool(r.get("fork")),
        commits_ahead=ahead_by,
        pushed_at=r.get("pushed_at") or "",
        parent_pushed_at=parent.get("pushed_at") or "",
    )
    score_res = compute_quality_score(signals)

    return RepositoryRecord(
        full_name=r["full_name"],
        owner=(r.get("owner") or {}).get("login", owner),
        name=r.get("name", name),
        description=signals.description,
        homepage_url=r.get("homepage") or "",
        language=r.get("language") or "",
        license_spdx=signals.license_spdx,
        stars=int(r.get("stargazers_count") or 0),
        forks_count=int(r.get("forks_count") or 0),
        is_fork=signals.is_fork,
        parent_full_name=parent.get("full_name") or "",
        parent_pushed_at=signals.parent_pushed_at,
        commits_ahead=ahead_by,
        upstream_abandoned=score_res.upstream_abandoned,
        readme_length=len(readme_text.strip()),
        readme_excerpt=build_readme_excerpt(readme_text),
        readme_text=readme_text,
        docs={},
        has_releases=bool(releases),
        latest_release_tag=releases[0].get("tag_name", "") if releases else "",
        has_ci=has_ci,
        topics=r.get("topics") or [],
        score_breakdown=score_res.breakdown,
        quality_score=score_res.score,
        pushed_at=signals.pushed_at,
    )

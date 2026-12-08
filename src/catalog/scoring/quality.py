"""Deterministic quality and living-fork scorer."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


@dataclass
class RepoSignals:
    is_archived: bool = False
    is_disabled: bool = False
    readme_text: str = ""
    description: str = ""
    topics: list[str] | None = None
    license_spdx: str = ""
    has_releases: bool = False
    has_ci: bool = False
    has_tests: bool = False
    has_manifest: bool = False
    total_commits: int = 0
    disk_usage_kb: int = 0
    created_at: str = ""
    is_fork: bool = False
    commits_ahead: int = 0
    pushed_at: str = ""
    parent_pushed_at: str = ""


@dataclass
class ScoreResult:
    score: float
    breakdown: dict[str, float]
    upstream_abandoned: bool
    rejected_reason: str = ""


def _parse_iso(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def compute_quality_score(signals: RepoSignals) -> ScoreResult:
    """Compute a 0-100 engineering quality score independent of star count."""
    if signals.is_archived or signals.is_disabled:
        return ScoreResult(0.0, {}, False, "archived_or_disabled")

    readme_len = len(signals.readme_text.strip())
    if readme_len < 150:
        return ScoreResult(0.0, {}, False, "readme_too_short")

    pushed_dt = _parse_iso(signals.pushed_at)
    parent_dt = _parse_iso(signals.parent_pushed_at)
    upstream_abandoned = False
    if signals.is_fork and pushed_dt and parent_dt:
        if pushed_dt - parent_dt >= timedelta(days=30):
            upstream_abandoned = True

    if signals.is_fork and signals.commits_ahead <= 0 and not upstream_abandoned:
        return ScoreResult(0.0, {}, False, "unmodified_fork")

    breakdown: dict[str, float] = {}

    if readme_len >= 500:
        breakdown["readme_base"] = 15.0
    else:
        breakdown["readme_base"] = 8.0

    has_headings = "#" in signals.readme_text
    if readme_len >= 2000 and has_headings:
        breakdown["readme_detailed"] = 10.0

    if len(signals.description.strip()) >= 10:
        breakdown["description"] = 10.0

    if len(signals.topics or []) >= 2:
        breakdown["topics"] = 10.0

    if signals.license_spdx and signals.license_spdx.upper() != "NOASSERTION":
        breakdown["license"] = 10.0

    if signals.has_releases:
        breakdown["releases"] = 15.0

    if signals.has_ci:
        breakdown["ci_workflows"] = 10.0

    if signals.has_tests:
        breakdown["tests"] = 10.0

    if signals.has_manifest:
        breakdown["build_manifest"] = 5.0

    if signals.total_commits >= 30:
        breakdown["commit_depth"] = 10.0
    elif signals.total_commits >= 10:
        breakdown["commit_depth"] = 5.0

    created_dt = _parse_iso(signals.created_at)
    if created_dt and pushed_dt and (pushed_dt - created_dt >= timedelta(days=14)):
        breakdown["longevity"] = 5.0

    if signals.is_fork and signals.commits_ahead >= 3:
        breakdown["living_fork_divergence"] = 10.0

    if upstream_abandoned:
        breakdown["upstream_abandoned_bonus"] = 10.0

    if (
        0 < signals.disk_usage_kb <= 15
        and signals.total_commits <= 2
        and not signals.has_releases
    ):
        breakdown["tiny_wrapper_penalty"] = -15.0

    total = max(0.0, min(100.0, sum(breakdown.values())))
    return ScoreResult(
        score=round(total, 1),
        breakdown=breakdown,
        upstream_abandoned=upstream_abandoned,
    )


def build_readme_excerpt(readme_text: str, max_chars: int = 1200) -> str:
    """Extract a clean plain-text excerpt from Markdown/HTML README."""
    lines = []
    for raw in readme_text.splitlines():
        line = re.sub(r"<[^>]+>", " ", raw).strip()
        if not line or line.startswith("![") or line.startswith("[!["):
            continue
        if line.startswith("#"):
            line = line.lstrip("#").strip()
        line = re.sub(r"\s+", " ", line).strip()
        if not line:
            continue
        lines.append(line)
        if sum(len(x) for x in lines) >= max_chars:
            break
    joined = " ".join(lines)
    if len(joined) > max_chars:
        return joined[: max_chars - 1].rstrip() + "…"
    return joined

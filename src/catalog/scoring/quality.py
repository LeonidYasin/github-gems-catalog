"""Deterministic continuous quality and living-fork scorer."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta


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
    open_issues: int = 0
    open_prs: int = 0
    created_at: str = ""
    is_fork: bool = False
    commits_ahead: int = 0
    pushed_at: str = ""
    parent_pushed_at: str = ""
    readme_length_override: int | None = None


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
    """Compute a continuous 0.0-100.0 engineering quality score independent of star count."""
    if signals.is_archived or signals.is_disabled:
        return ScoreResult(0.0, {}, False, "archived_or_disabled")

    readme_len = (
        signals.readme_length_override
        if signals.readme_length_override is not None
        else len(signals.readme_text.strip())
    )
    if readme_len < 150:
        return ScoreResult(0.0, {}, False, "readme_too_short")

    pushed_dt = _parse_iso(signals.pushed_at)
    parent_dt = _parse_iso(signals.parent_pushed_at)
    upstream_abandoned = False
    stale_days = 0.0
    if signals.is_fork and pushed_dt and parent_dt:
        delta = pushed_dt - parent_dt
        if delta >= timedelta(days=30):
            upstream_abandoned = True
            stale_days = delta.total_seconds() / 86400.0

    if signals.is_fork and signals.commits_ahead <= 0 and not upstream_abandoned:
        return ScoreResult(0.0, {}, False, "unmodified_fork")

    breakdown: dict[str, float] = {}

    breakdown["readme_depth"] = round(
        min(18.0, 5.0 + 4.5 * math.log10(max(1.0, readme_len / 150.0))), 1
    )
    if "#" in signals.readme_text:
        breakdown["readme_headings"] = 4.0

    desc_len = len(signals.description.strip())
    if desc_len >= 40:
        breakdown["description"] = 10.0
    elif desc_len >= 10:
        breakdown["description"] = 7.0

    topic_count = len(signals.topics or [])
    if topic_count > 0:
        breakdown["topics"] = round(min(8.0, topic_count * 2.5), 1)

    if signals.license_spdx and signals.license_spdx.upper() != "NOASSERTION":
        breakdown["license"] = 8.0

    if signals.has_releases:
        breakdown["releases"] = 12.0

    if signals.has_ci:
        breakdown["ci_workflows"] = 8.0

    if signals.has_tests:
        breakdown["tests"] = 8.0

    if signals.has_manifest:
        breakdown["build_manifest"] = 4.0

    if signals.total_commits > 0:
        breakdown["commit_depth"] = round(
            min(10.0, 3.5 * math.log10(1.0 + signals.total_commits)), 1
        )

    if signals.disk_usage_kb > 0:
        breakdown["code_footprint"] = round(
            min(5.0, 1.8 * math.log10(1.0 + signals.disk_usage_kb / 10.0)), 1
        )

    created_dt = _parse_iso(signals.created_at)
    if created_dt and pushed_dt and pushed_dt > created_dt:
        age_days = (pushed_dt - created_dt).total_seconds() / 86400.0
        if age_days >= 1.0:
            breakdown["longevity"] = round(min(5.0, age_days / 36.0), 1)

    activity = max(0, signals.open_issues) + max(0, signals.open_prs)
    if activity > 0:
        breakdown["community"] = round(min(3.0, 1.5 * math.log10(1.0 + activity)), 1)

    if signals.is_fork and signals.commits_ahead >= 1:
        breakdown["living_fork_divergence"] = round(
            min(8.0, 3.0 + 3.0 * math.log10(1.0 + signals.commits_ahead)), 1
        )

    if upstream_abandoned:
        breakdown["upstream_abandoned_bonus"] = round(
            min(8.0, 4.0 + max(0.0, stale_days - 30.0) / 30.0), 1
        )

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

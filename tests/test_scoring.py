"""Unit tests for quality and living-fork scoring."""

from catalog.scoring.quality import (
    RepoSignals,
    build_readme_excerpt,
    compute_quality_score,
)


def test_rejects_empty_or_short_readme():
    res = compute_quality_score(
        RepoSignals(readme_text="hello world", description="short test")
    )
    assert res.score == 0.0
    assert res.rejected_reason == "readme_too_short"


def test_rejects_archived_repo():
    res = compute_quality_score(
        RepoSignals(
            is_archived=True,
            readme_text="x" * 600,
            description="A nice tool",
        )
    )
    assert res.score == 0.0
    assert res.rejected_reason == "archived_or_disabled"


def test_rejects_unmodified_fork():
    res = compute_quality_score(
        RepoSignals(
            is_fork=True,
            commits_ahead=0,
            pushed_at="2026-05-01T00:00:00Z",
            parent_pushed_at="2026-05-10T00:00:00Z",
            readme_text="x" * 600,
        )
    )
    assert res.score == 0.0
    assert res.rejected_reason == "unmodified_fork"


def test_scores_zero_star_documented_repo_high():
    readme = "# My Tool\n\n" + ("Detailed documentation line.\n" * 90)
    res = compute_quality_score(
        RepoSignals(
            readme_text=readme,
            description="Fast CLI utility for log inspection and filtering",
            topics=["cli", "logs", "python"],
            license_spdx="MIT",
            has_releases=True,
            has_ci=True,
            has_tests=True,
            has_manifest=True,
            total_commits=120,
            disk_usage_kb=1500,
            open_issues=4,
            created_at="2026-01-01T00:00:00Z",
            pushed_at="2026-06-01T00:00:00Z",
        )
    )
    assert res.score >= 85.0
    assert res.rejected_reason == ""
    assert res.breakdown["license"] == 8.0
    assert res.breakdown["releases"] == 12.0
    assert res.breakdown["tests"] == 8.0
    assert res.breakdown["commit_depth"] > 6.0


def test_continuous_scoring_breaks_ties_by_commits_and_footprint():
    readme = "# Tool\n\n" + ("Usage guide.\n" * 60)
    shallow = compute_quality_score(
        RepoSignals(
            readme_text=readme,
            description="A nice tool for developers",
            license_spdx="MIT",
            total_commits=5,
            disk_usage_kb=40,
        )
    )
    deep = compute_quality_score(
        RepoSignals(
            readme_text=readme,
            description="A nice tool for developers",
            license_spdx="MIT",
            total_commits=250,
            disk_usage_kb=2400,
        )
    )
    assert deep.score > shallow.score


def test_penalizes_tiny_wrapper_repo():
    readme = "# AI Wrapper\n\n" + ("Nice marketing text.\n" * 40)
    res = compute_quality_score(
        RepoSignals(
            readme_text=readme,
            description="Empty wrapper repo",
            disk_usage_kb=8,
            total_commits=1,
            has_releases=False,
        )
    )
    assert res.breakdown["tiny_wrapper_penalty"] == -15.0
    assert res.score < 20.0


def test_scores_living_fork_with_abandoned_upstream():
    readme = "# Enhanced Fork\n\n" + ("New features and bugfixes.\n" * 30)
    res = compute_quality_score(
        RepoSignals(
            is_fork=True,
            commits_ahead=7,
            pushed_at="2026-08-01T00:00:00Z",
            parent_pushed_at="2025-01-01T00:00:00Z",
            readme_text=readme,
            description="Maintained fork with ARM64 fixes",
            topics=["fork", "arm64"],
            license_spdx="Apache-2.0",
        )
    )
    assert res.upstream_abandoned is True
    assert res.score >= 40.0
    assert res.breakdown["living_fork_divergence"] > 5.0
    assert res.breakdown["upstream_abandoned_bonus"] == 8.0


def test_readme_excerpt_strips_badges_headings_and_html():
    raw = '<p align="center"><img src="icon.png"/></p>\n![badge](https://img.shields.io/a.svg)\n# Title\nUseful summary line.'
    assert build_readme_excerpt(raw) == "Title Useful summary line."

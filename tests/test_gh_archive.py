"""Unit tests for GH Archive NDJSON filtering and slug parsing."""

import json

from catalog.ingest.gh_archive import extract_candidates_from_lines
from catalog.ingest.graphql_enricher import parse_github_repo_slug


def test_extract_candidates_filters_bots_and_empty_pushes():
    lines = [
        json.dumps(
            {
                "type": "PushEvent",
                "actor": {"login": "dependabot[bot]"},
                "repo": {"name": "org/bot-repo"},
                "payload": {"size": 1},
            }
        ),
        json.dumps(
            {
                "type": "PushEvent",
                "actor": {"login": "alice"},
                "repo": {"name": "alice/empty-push"},
                "payload": {"size": 0},
            }
        ),
        json.dumps(
            {
                "type": "PushEvent",
                "actor": {"login": "alice"},
                "repo": {"name": "alice/real-tool"},
                "payload": {"size": 2},
            }
        ),
        json.dumps(
            {
                "type": "ReleaseEvent",
                "actor": {"login": "bob"},
                "repo": {"name": "bob/forked-app"},
                "payload": {"action": "published"},
            }
        ),
        json.dumps(
            {
                "type": "PushEvent",
                "actor": {"login": "charlie"},
                "repo": {"name": "charlie/modern-push"},
                "payload": {
                    "ref": "refs/heads/main",
                    "head": "cfdb7475edda0a70f00aea44be65b6b16f749963",
                    "before": "679e889809570ae8b1ba28c2daf3c9ec60ac8a74",
                },
            }
        ),
        json.dumps(
            {
                "type": "PushEvent",
                "actor": {"login": "alice"},
                "repo": {"name": "alice/real-tool"},
                "payload": {"size": 1},
            }
        ),
        "not-valid-json",
    ]
    result = extract_candidates_from_lines(lines)
    assert result == ["alice/real-tool", "bob/forked-app", "charlie/modern-push"]


def test_parse_github_repo_slug():
    assert parse_github_repo_slug("https://github.com/user/my-fork/") == ("user", "my-fork")
    assert parse_github_repo_slug("https://github.com/user/my-fork.git") == ("user", "my-fork")
    assert parse_github_repo_slug("user/my-fork") == ("user", "my-fork")
    assert parse_github_repo_slug("invalid-slug") is None

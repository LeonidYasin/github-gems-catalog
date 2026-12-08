CREATE TABLE IF NOT EXISTS repositories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name TEXT UNIQUE NOT NULL,
    owner TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    homepage_url TEXT NOT NULL DEFAULT '',
    language TEXT NOT NULL DEFAULT '',
    license_spdx TEXT NOT NULL DEFAULT '',
    stars INTEGER NOT NULL DEFAULT 0,
    forks_count INTEGER NOT NULL DEFAULT 0,
    is_fork INTEGER NOT NULL DEFAULT 0,
    parent_full_name TEXT NOT NULL DEFAULT '',
    parent_pushed_at TEXT NOT NULL DEFAULT '',
    commits_ahead INTEGER NOT NULL DEFAULT 0,
    upstream_abandoned INTEGER NOT NULL DEFAULT 0,
    readme_length INTEGER NOT NULL DEFAULT 0,
    readme_excerpt TEXT NOT NULL DEFAULT '',
    readme_text TEXT NOT NULL DEFAULT '',
    docs_json TEXT NOT NULL DEFAULT '{}',
    has_releases INTEGER NOT NULL DEFAULT 0,
    latest_release_tag TEXT NOT NULL DEFAULT '',
    has_ci INTEGER NOT NULL DEFAULT 0,
    has_tests INTEGER NOT NULL DEFAULT 0,
    has_manifest INTEGER NOT NULL DEFAULT 0,
    total_commits INTEGER NOT NULL DEFAULT 0,
    disk_usage_kb INTEGER NOT NULL DEFAULT 0,
    open_issues INTEGER NOT NULL DEFAULT 0,
    open_prs INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '',
    topics_json TEXT NOT NULL DEFAULT '[]',
    score_breakdown_json TEXT NOT NULL DEFAULT '{}',
    quality_score REAL NOT NULL DEFAULT 0.0,
    ai_score REAL DEFAULT NULL,
    ai_category TEXT NOT NULL DEFAULT '',
    ai_summary_ru TEXT NOT NULL DEFAULT '',
    ai_is_spam INTEGER NOT NULL DEFAULT 0,
    ai_analyzed_at TEXT NOT NULL DEFAULT '',
    combined_score REAL NOT NULL DEFAULT 0.0,
    pushed_at TEXT NOT NULL DEFAULT '',
    indexed_at TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_repos_quality ON repositories(quality_score DESC);
CREATE INDEX IF NOT EXISTS idx_repos_stars ON repositories(stars);
CREATE INDEX IF NOT EXISTS idx_repos_fork ON repositories(is_fork, upstream_abandoned);
CREATE INDEX IF NOT EXISTS idx_repos_lang ON repositories(language);

CREATE VIRTUAL TABLE IF NOT EXISTS repositories_fts USING fts5(
    full_name,
    description,
    topics_json,
    readme_excerpt,
    content='repositories',
    content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS repos_ai AFTER INSERT ON repositories BEGIN
    INSERT INTO repositories_fts(rowid, full_name, description, topics_json, readme_excerpt)
    VALUES (new.id, new.full_name, new.description, new.topics_json, new.readme_excerpt);
END;

CREATE TRIGGER IF NOT EXISTS repos_ad AFTER DELETE ON repositories BEGIN
    INSERT INTO repositories_fts(repositories_fts, rowid, full_name, description, topics_json, readme_excerpt)
    VALUES ('delete', old.id, old.full_name, old.description, old.topics_json, old.readme_excerpt);
END;

CREATE TRIGGER IF NOT EXISTS repos_au AFTER UPDATE ON repositories BEGIN
    INSERT INTO repositories_fts(repositories_fts, rowid, full_name, description, topics_json, readme_excerpt)
    VALUES ('delete', old.id, old.full_name, old.description, old.topics_json, old.readme_excerpt);
    INSERT INTO repositories_fts(rowid, full_name, description, topics_json, readme_excerpt)
    VALUES (new.id, new.full_name, new.description, new.topics_json, new.readme_excerpt);
END;

CREATE TABLE IF NOT EXISTS ingestion_queue (
    full_name TEXT PRIMARY KEY,
    source TEXT NOT NULL DEFAULT 'gharchive',
    priority INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_queue_priority ON ingestion_queue(priority DESC, created_at ASC);

CREATE TABLE IF NOT EXISTS backfill_grid (
    hour_key TEXT PRIMARY KEY,
    day_date TEXT NOT NULL,
    hour_utc INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    candidates_found INTEGER NOT NULL DEFAULT 0,
    candidates_queued INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    processed_at TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_backfill_status ON backfill_grid(status, day_date DESC);

CREATE TABLE IF NOT EXISTS checked_repos (
    full_name TEXT PRIMARY KEY,
    checked_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_checked_at ON checked_repos(checked_at);

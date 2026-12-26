PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS owner (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL DEFAULT 'Me',
    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    created_at INTEGER NOT NULL DEFAULT (strftime('%s', 'now'))
);

CREATE TABLE IF NOT EXISTS app_setting (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS capture_session (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    title TEXT NOT NULL DEFAULT '未命名纪要',
    context_text TEXT NOT NULL DEFAULT '',   -- 背景 / 主题，用于引导总结
    continued_from TEXT NOT NULL DEFAULT '',  -- 继承自哪一场纪要（checkpoint 续接）
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'archived', 'discarded')),
    started_at INTEGER NOT NULL,
    ended_at INTEGER,          -- 旧字段，保留兼容
    archived_at INTEGER,
    head_seq INTEGER NOT NULL DEFAULT 0,
    last_covered_seq INTEGER NOT NULL DEFAULT 0,
    draft_version INTEGER NOT NULL DEFAULT 0,
    head_artifact_id TEXT,
    final_artifact_id TEXT,    -- 旧字段，保留兼容
    minutes_id TEXT,
    auto_summary_seconds INTEGER NOT NULL DEFAULT 60,
    auto_close_at INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS message (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    capture_session_id TEXT REFERENCES capture_session(id),
    seq INTEGER,
    client_msg_id TEXT,
    role TEXT NOT NULL DEFAULT 'user',
    kind TEXT NOT NULL DEFAULT 'text' CHECK (kind IN ('text', 'attachment', 'mixed')),
    text TEXT NOT NULL DEFAULT '',
    derived_text TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',     -- URL 剪藏的原始链接（普通消息为空）
    source_title TEXT NOT NULL DEFAULT '',   -- URL 剪藏的标题
    status TEXT NOT NULL DEFAULT 'ready' CHECK (status IN ('pending', 'ready', 'failed', 'deleted')),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS attachment (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    mime TEXT NOT NULL DEFAULT 'application/octet-stream',
    ext TEXT NOT NULL DEFAULT '',
    storage_path TEXT NOT NULL,
    orig_name TEXT NOT NULL DEFAULT '',
    parse_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (parse_status IN ('pending', 'parsed', 'failed', 'skipped')),
    parse_error TEXT,
    text_content TEXT NOT NULL DEFAULT '',
    width INTEGER, height INTEGER, page_count INTEGER,
    usage_mode TEXT NOT NULL DEFAULT 'auto'
        CHECK (usage_mode IN ('auto', 'source', 'illustration')),
    resolved_role TEXT NOT NULL DEFAULT 'illustration'
        CHECK (resolved_role IN ('source', 'illustration')),
    caption TEXT NOT NULL DEFAULT '',
    vision_text TEXT NOT NULL DEFAULT '',
    vision_status TEXT NOT NULL DEFAULT 'skipped'
        CHECK (vision_status IN ('pending', 'ready', 'failed', 'skipped')),
    vision_recommendation TEXT NOT NULL DEFAULT '',
    ref_count INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    UNIQUE (owner_id, sha256)
);

CREATE TABLE IF NOT EXISTS message_attachment (
    message_id TEXT NOT NULL REFERENCES message(id) ON DELETE CASCADE,
    attachment_id TEXT NOT NULL REFERENCES attachment(id),
    ordinal INTEGER NOT NULL DEFAULT 0,
    usage_mode TEXT NOT NULL DEFAULT 'auto'
        CHECK (usage_mode IN ('auto', 'source', 'illustration')),
    resolved_role TEXT NOT NULL DEFAULT 'illustration'
        CHECK (resolved_role IN ('source', 'illustration')),
    PRIMARY KEY (message_id, attachment_id)
);

CREATE TABLE IF NOT EXISTS minutes (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    session_id TEXT NOT NULL UNIQUE REFERENCES capture_session(id),
    status TEXT NOT NULL DEFAULT 'rolling'
        CHECK (status IN ('rolling', 'finalizing', 'final', 'edited')),
    head_artifact_id TEXT,
    final_artifact_id TEXT,
    version INTEGER NOT NULL DEFAULT 0,
    title TEXT,
    action_items_json TEXT NOT NULL DEFAULT '[]',
    finalized_at INTEGER,
    user_edited_at INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS summary_artifact (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    scope TEXT NOT NULL DEFAULT 'session',
    target_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('rolling_draft', 'final', 'manual_edit')),
    version INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'ready'
        CHECK (status IN ('ready', 'superseded', 'frozen', 'failed')),
    parent_id TEXT REFERENCES summary_artifact(id),
    covered_from_seq INTEGER,
    covered_to_seq INTEGER,
    content_json TEXT NOT NULL DEFAULT '{}',
    md TEXT NOT NULL DEFAULT '',
    source_refs_json TEXT NOT NULL DEFAULT '[]',
    anchors_json TEXT NOT NULL DEFAULT '[]',
    meta_json TEXT NOT NULL DEFAULT '{}',
    prompt_version TEXT,
    model TEXT,
    created_at INTEGER NOT NULL,
    superseded_by TEXT REFERENCES summary_artifact(id),
    UNIQUE (scope, target_id, kind, version)
);

CREATE TABLE IF NOT EXISTS job (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    type TEXT NOT NULL,
    dedupe_key TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'dead', 'cancelled')),
    payload_json TEXT NOT NULL DEFAULT '{}',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    scheduled_at INTEGER NOT NULL,
    started_at INTEGER,
    finished_at INTEGER,
    lease_until INTEGER,
    heartbeat_at INTEGER,
    last_error TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS export (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    target_type TEXT NOT NULL DEFAULT 'minutes',
    target_id TEXT NOT NULL,
    artifact_id TEXT REFERENCES summary_artifact(id),
    format TEXT NOT NULL DEFAULT 'md',
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'rendering', 'ready', 'failed')),
    file_path TEXT,
    filename TEXT,
    size_bytes INTEGER,
    stale INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    finished_at INTEGER
);

CREATE TABLE IF NOT EXISTS ai_document (
    session_id TEXT PRIMARY KEY REFERENCES capture_session(id) ON DELETE CASCADE,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    artifact_id TEXT NOT NULL,
    head_seq INTEGER NOT NULL,
    prompt_version TEXT NOT NULL,
    layout TEXT NOT NULL DEFAULT 'custom',
    kicker TEXT NOT NULL DEFAULT '',
    tabs_json TEXT NOT NULL DEFAULT '[]',
    model TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_call (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    task TEXT NOT NULL,
    model TEXT,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    latency_ms INTEGER,
    status TEXT NOT NULL DEFAULT 'ok',
    error TEXT,
    error_type TEXT,
    prompt_version TEXT,
    attempts INTEGER,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS message_label (
    message_id TEXT NOT NULL REFERENCES message(id) ON DELETE CASCADE,
    label TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (message_id, label)
);

CREATE TABLE IF NOT EXISTS summary_segment (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    session_id TEXT NOT NULL REFERENCES capture_session(id) ON DELETE CASCADE,
    artifact_id TEXT REFERENCES summary_artifact(id) ON DELETE SET NULL,
    level INTEGER NOT NULL DEFAULT 1,
    ordinal INTEGER NOT NULL DEFAULT 0,
    from_seq INTEGER,
    to_seq INTEGER,
    content_json TEXT NOT NULL DEFAULT '{}',
    md TEXT NOT NULL DEFAULT '',
    model TEXT,
    prompt_version TEXT,
    tokens_in INTEGER,
    tokens_out INTEGER,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS session_checkpoint (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    session_id TEXT NOT NULL REFERENCES capture_session(id) ON DELETE CASCADE,
    covered_to_seq INTEGER NOT NULL DEFAULT 0,
    content_json TEXT NOT NULL DEFAULT '{}',
    md TEXT NOT NULL DEFAULT '',
    model TEXT,
    prompt_version TEXT,
    created_at INTEGER NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_message_client
    ON message(owner_id, client_msg_id) WHERE client_msg_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_message_seq
    ON message(capture_session_id, seq) WHERE seq IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_message_session ON message(capture_session_id, seq);
CREATE INDEX IF NOT EXISTS ix_message_owner_time ON message(owner_id, created_at);
CREATE INDEX IF NOT EXISTS ix_session_owner_status ON capture_session(owner_id, status);
CREATE INDEX IF NOT EXISTS ux_artifact_chain
    ON summary_artifact(scope, target_id, kind, version);
CREATE INDEX IF NOT EXISTS ix_artifact_target ON summary_artifact(target_id, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS ux_job_dedupe_live
    ON job(owner_id, type, dedupe_key) WHERE status IN ('queued', 'running');
CREATE INDEX IF NOT EXISTS ix_job_pick ON job(status, scheduled_at) WHERE status = 'queued';
CREATE INDEX IF NOT EXISTS ix_export_target ON export(target_id, created_at);
CREATE INDEX IF NOT EXISTS ix_message_label_message ON message_label(message_id);
CREATE INDEX IF NOT EXISTS ix_segment_session ON summary_segment(session_id, created_at);
CREATE INDEX IF NOT EXISTS ix_segment_artifact ON summary_segment(artifact_id);
CREATE INDEX IF NOT EXISTS ix_checkpoint_session ON session_checkpoint(session_id, created_at);
CREATE INDEX IF NOT EXISTS ix_session_continued_from ON capture_session(continued_from);
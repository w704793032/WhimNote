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
    inbox_state TEXT NOT NULL DEFAULT 'kept' CHECK (inbox_state IN ('new', 'kept', 'archived')), -- v0.6 收件箱状态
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

-- ===== v0.6 个人助理（Agent Core / life / memory / travel）=====
-- 设计：[v06-个人助理系统设计](docs/v06-个人助理系统设计.md)。旧表只给 message 增加 inbox_state（见 db._migrate_v06）。

CREATE TABLE IF NOT EXISTS task (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'task' CHECK (kind IN ('task', 'promise', 'waiting')),
    status TEXT NOT NULL DEFAULT 'todo' CHECK (status IN ('todo', 'doing', 'done', 'cancelled')),
    priority INTEGER NOT NULL DEFAULT 1 CHECK (priority BETWEEN 0 AND 2),
    due_at INTEGER,
    counterparty TEXT NOT NULL DEFAULT '',
    project TEXT NOT NULL DEFAULT '',
    source_refs_json TEXT NOT NULL DEFAULT '[]',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    completed_at INTEGER
);
CREATE INDEX IF NOT EXISTS ix_task_owner_status_due ON task(owner_id, status, due_at);
CREATE INDEX IF NOT EXISTS ix_task_owner_kind ON task(owner_id, kind, status);

CREATE TABLE IF NOT EXISTS reminder (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    text TEXT NOT NULL,
    remind_at INTEGER NOT NULL,            -- 首次提醒的 UTC epoch 秒
    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    recurrence_rule TEXT NOT NULL DEFAULT '',   -- 受限 RRULE 子集：FREQ=DAILY|WEEKLY|MONTHLY;INTERVAL=;COUNT=;UNTIL=
    task_id TEXT,
    event_id TEXT,
    status TEXT NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled', 'done', 'dismissed')),
    next_fire_at INTEGER NOT NULL,
    last_fired_at INTEGER,
    channels_json TEXT NOT NULL DEFAULT '["in_app"]',
    source_refs_json TEXT NOT NULL DEFAULT '[]',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_reminder_due ON reminder(status, next_fire_at);
CREATE INDEX IF NOT EXISTS ix_reminder_task ON reminder(task_id);

CREATE TABLE IF NOT EXISTS reminder_delivery (
    id TEXT PRIMARY KEY,
    reminder_id TEXT NOT NULL REFERENCES reminder(id) ON DELETE CASCADE,
    occurrence_at INTEGER NOT NULL,
    channel TEXT NOT NULL CHECK (channel IN ('in_app', 'browser', 'email')),
    status TEXT NOT NULL CHECK (status IN ('sent', 'failed', 'skipped')),
    attempts INTEGER NOT NULL DEFAULT 1,
    error TEXT,
    sent_at INTEGER,
    created_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_reminder_delivery ON reminder_delivery(reminder_id, occurrence_at, channel);

CREATE TABLE IF NOT EXISTS calendar_event (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    title TEXT NOT NULL,
    start_at INTEGER NOT NULL,
    end_at INTEGER NOT NULL,
    all_day INTEGER NOT NULL DEFAULT 0,
    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    location TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    source_refs_json TEXT NOT NULL DEFAULT '[]',
    trip_id TEXT,
    trip_version INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_calendar_event_time ON calendar_event(owner_id, start_at, end_at);
CREATE INDEX IF NOT EXISTS ix_calendar_event_trip ON calendar_event(trip_id, trip_version);

CREATE TABLE IF NOT EXISTS memory_item (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    kind TEXT NOT NULL DEFAULT 'fact' CHECK (kind IN ('fact', 'preference')),
    subject TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    valid_from INTEGER,
    valid_until INTEGER,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded', 'deleted')),
    source_refs_json TEXT NOT NULL DEFAULT '[]',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_memory_owner_status ON memory_item(owner_id, status, subject);

-- 统一检索物化 + FTS5 trigram；rowid 与 search_doc.id 对齐。派生数据，可重建。
CREATE TABLE IF NOT EXISTS search_doc (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_type TEXT NOT NULL CHECK (doc_type IN ('message', 'summary', 'memory', 'agent', 'trip')),
    doc_id TEXT NOT NULL,
    session_id TEXT,
    title TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    source_refs_json TEXT NOT NULL DEFAULT '[]',
    updated_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_search_doc ON search_doc(doc_type, doc_id);
CREATE INDEX IF NOT EXISTS ix_search_doc_session ON search_doc(session_id);
CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(text, tokenize='trigram');
CREATE INDEX IF NOT EXISTS ix_message_inbox ON message(inbox_state, created_at);

CREATE TABLE IF NOT EXISTS change_set (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    origin TEXT NOT NULL DEFAULT 'assistant' CHECK (origin IN ('inbox', 'assistant', 'user', 'job', 'system')),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'applied', 'rejected', 'expired', 'undone')),
    title TEXT NOT NULL DEFAULT '',
    summary_md TEXT NOT NULL DEFAULT '',
    items_json TEXT NOT NULL DEFAULT '[]',
    source_refs_json TEXT NOT NULL DEFAULT '[]',
    thread_id TEXT,
    message_id TEXT,
    idempotency_key TEXT UNIQUE,
    created_at INTEGER NOT NULL,
    resolved_at INTEGER
);
CREATE INDEX IF NOT EXISTS ix_change_status ON change_set(owner_id, status, created_at);

CREATE TABLE IF NOT EXISTS agent_thread (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    kind TEXT NOT NULL DEFAULT 'assistant' CHECK (kind IN ('assistant', 'trip')),
    ref_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    state_json TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_agent_thread_kind ON agent_thread(owner_id, kind, ref_id);

CREATE TABLE IF NOT EXISTS agent_message (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    thread_id TEXT NOT NULL REFERENCES agent_thread(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content_md TEXT NOT NULL DEFAULT '',
    citations_json TEXT NOT NULL DEFAULT '[]',
    change_set_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_agent_message_thread ON agent_message(thread_id, created_at);

CREATE TABLE IF NOT EXISTS trip (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    title TEXT NOT NULL DEFAULT '未命名行程',
    destination TEXT NOT NULL DEFAULT '',
    departure_city TEXT NOT NULL DEFAULT '',
    start_date TEXT NOT NULL DEFAULT '',
    days INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'planning', 'planned', 'needs_places', 'failed', 'archived')),
    brief_json TEXT NOT NULL DEFAULT '{}',
    source_refs_json TEXT NOT NULL DEFAULT '[]',
    current_version INTEGER NOT NULL DEFAULT 0,
    current_version_id TEXT,
    applied_version INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_trip_owner_status ON trip(owner_id, status, updated_at);

CREATE TABLE IF NOT EXISTS trip_version (
    id TEXT PRIMARY KEY,
    trip_id TEXT NOT NULL REFERENCES trip(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    itinerary_json TEXT NOT NULL,
    reply_md TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    model TEXT,
    prompt_version TEXT,
    created_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_trip_version ON trip_version(trip_id, version);

CREATE TABLE IF NOT EXISTS briefing (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    kind TEXT NOT NULL DEFAULT 'daily' CHECK (kind IN ('daily', 'weekly')),
    date_key TEXT NOT NULL,
    content_json TEXT NOT NULL DEFAULT '{}',
    md TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_briefing_owner_kind_date ON briefing(owner_id, kind, date_key);

import contextlib
import logging
import sqlite3
import time
from pathlib import Path

from .config import get_settings, normalize_auto_summary_seconds
from .ids import ulid

logger = logging.getLogger("whimnote.db")


def now() -> int:
    return int(time.time())


def connect() -> sqlite3.Connection:
    settings = get_settings()
    conn = sqlite3.connect(settings.database_path, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


@contextlib.contextmanager
def read_conn():
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


@contextlib.contextmanager
def write_tx():
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        with contextlib.suppress(Exception):
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


_MIGRATION_V03_SQL = """
CREATE TABLE capture_session_v3 (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owner(id),
    title TEXT NOT NULL DEFAULT '未命名纪要',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'archived', 'discarded')),
    started_at INTEGER NOT NULL,
    ended_at INTEGER,
    archived_at INTEGER,
    head_seq INTEGER NOT NULL DEFAULT 0,
    last_covered_seq INTEGER NOT NULL DEFAULT 0,
    draft_version INTEGER NOT NULL DEFAULT 0,
    head_artifact_id TEXT,
    final_artifact_id TEXT,
    minutes_id TEXT,
    auto_summary_seconds INTEGER NOT NULL DEFAULT 60,
    auto_close_at INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
INSERT INTO capture_session_v3 (
    id, owner_id, title, status, started_at, ended_at, archived_at,
    head_seq, last_covered_seq, draft_version, head_artifact_id,
    final_artifact_id, minutes_id, auto_summary_seconds, auto_close_at,
    created_at, updated_at
) SELECT
    id, owner_id, title,
    CASE
        WHEN status IN ('closing', 'closed') THEN 'archived'
        WHEN status = 'discarded' THEN 'discarded'
        ELSE 'active'
    END,
    started_at, ended_at,
    CASE WHEN status IN ('closing', 'closed') THEN COALESCE(closed_at, ended_at, updated_at) ELSE NULL END,
    head_seq, last_covered_seq, draft_version, head_artifact_id,
    final_artifact_id, minutes_id, 10, auto_close_at,
    created_at, updated_at
FROM capture_session;
DROP TABLE capture_session;
ALTER TABLE capture_session_v3 RENAME TO capture_session;
CREATE INDEX IF NOT EXISTS ix_session_owner_status ON capture_session(owner_id, status);
"""


def _migrate_capture_session(conn: sqlite3.Connection) -> None:
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(capture_session)")}
    if "auto_summary_seconds" in columns:
        return
    logger.warning("迁移 capture_session 到 v0.3（保留原有记录）")
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.executescript(_MIGRATION_V03_SQL)
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    violations = conn.execute("PRAGMA foreign_key_check").fetchall()
    if violations:
        logger.error("迁移后外键检查异常：%s", violations)


def _migrate_context_column(conn: sqlite3.Connection) -> None:
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(capture_session)")}
    if "context_text" in columns:
        return
    logger.info("为 capture_session 增加背景/主题字段")
    conn.execute("ALTER TABLE capture_session ADD COLUMN context_text TEXT NOT NULL DEFAULT ''")


def _migrate_attachment_roles(conn: sqlite3.Connection) -> None:
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(attachment)")}
    additions = {
        "usage_mode": "TEXT NOT NULL DEFAULT 'auto'",
        "resolved_role": "TEXT NOT NULL DEFAULT 'illustration'",
        "caption": "TEXT NOT NULL DEFAULT ''",
        "vision_text": "TEXT NOT NULL DEFAULT ''",
        "vision_status": "TEXT NOT NULL DEFAULT 'skipped'",
        "vision_recommendation": "TEXT NOT NULL DEFAULT ''",
    }
    for name, ddl in additions.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE attachment ADD COLUMN {name} {ddl}")


def _migrate_message_attachment_roles(conn: sqlite3.Connection) -> None:
    """把图片用途/角色从附件级迁移到消息-附件级（同一张图可在不同消息里用作来源或插图）。"""
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(message_attachment)")}
    added = False
    if "usage_mode" not in columns:
        conn.execute(
            "ALTER TABLE message_attachment ADD COLUMN usage_mode TEXT NOT NULL DEFAULT 'auto'"
        )
        added = True
    if "resolved_role" not in columns:
        conn.execute(
            "ALTER TABLE message_attachment ADD COLUMN resolved_role TEXT NOT NULL DEFAULT 'illustration'"
        )
        added = True
    if added:
        logger.info("为 message_attachment 增加图片用途/角色字段，并从附件记录回填")
        conn.execute(
            "UPDATE message_attachment SET "
            "usage_mode = COALESCE((SELECT a.usage_mode FROM attachment a WHERE a.id = message_attachment.attachment_id), usage_mode), "
            "resolved_role = COALESCE((SELECT a.resolved_role FROM attachment a WHERE a.id = message_attachment.attachment_id), resolved_role)"
        )


def _migrate_auto_summary_intervals(conn: sqlite3.Connection) -> None:
    """把旧的自动总结间隔（5/10/7 等）收敛到新的可选档位：关闭 / 30 / 60 / 120 / 600 秒。"""
    rows = conn.execute("SELECT id, auto_summary_seconds FROM capture_session").fetchall()
    changed = 0
    for row in rows:
        current = int(row["auto_summary_seconds"] or 0)
        normalized = normalize_auto_summary_seconds(current)
        if normalized != current:
            conn.execute(
                "UPDATE capture_session SET auto_summary_seconds = ? WHERE id = ?",
                (normalized, row["id"]),
            )
            changed += 1
    if changed:
        logger.info("已将 %s 场纪要的自动总结间隔收敛到新档位", changed)


def _add_missing_columns(conn: sqlite3.Connection, table: str, additions: dict[str, str]) -> None:
    """幂等补列：旧库升级时通过 ALTER TABLE 增加新字段，不重建已有表。

    表尚不存在（全新库）时直接跳过，由紧随其后的 schema.sql 创建带新列的完整表；
    这样迁移可以先于 schema.sql 执行，避免旧库索引引用尚未补齐的新列。
    """
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    if exists is None:
        return
    columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    added: list[str] = []
    for name, ddl in additions.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
            added.append(name)
    if added:
        logger.info("为 %s 增加字段：%s", table, ", ".join(added))


def _migrate_v05(conn: sqlite3.Connection) -> None:
    """v0.5：URL 剪藏来源、总结锚点/元信息、续接会话、LLM 调用错误分类与提示词版本。"""
    _add_missing_columns(conn, "capture_session", {
        "continued_from": "TEXT NOT NULL DEFAULT ''",
    })
    _add_missing_columns(conn, "message", {
        "source_url": "TEXT NOT NULL DEFAULT ''",
        "source_title": "TEXT NOT NULL DEFAULT ''",
    })
    _add_missing_columns(conn, "summary_artifact", {
        "anchors_json": "TEXT NOT NULL DEFAULT '[]'",
        "meta_json": "TEXT NOT NULL DEFAULT '{}'",
    })
    _add_missing_columns(conn, "llm_call", {
        "error_type": "TEXT",
        "prompt_version": "TEXT",
        "attempts": "INTEGER",
    })


def _migrate_v06(conn: sqlite3.Connection) -> None:
    """v0.6 个人助理：仅给已有 message 补 inbox_state；新表由 schema.sql 创建。"""
    _add_missing_columns(conn, "message", {
        "inbox_state": "TEXT NOT NULL DEFAULT 'kept'",
    })

def init_db() -> None:
    settings = get_settings()
    settings.ensure_dirs()
    schema = (Path(__file__).with_name("schema.sql")).read_text(encoding="utf-8")
    conn = connect()
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        # 先给旧库补齐 v0.5 新增列（表不存在时是 no-op），再执行 schema；
        # 否则 schema 里的 ix_session_continued_from 会在旧库上因缺列而启动失败。
        _migrate_v05(conn)
        _migrate_v06(conn)
        conn.executescript(schema)
        _migrate_capture_session(conn)
        _migrate_context_column(conn)
        _migrate_attachment_roles(conn)
        _migrate_message_attachment_roles(conn)
        _migrate_auto_summary_intervals(conn)
        row = conn.execute("SELECT id FROM owner WHERE id = 'local'").fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO owner (id, display_name, timezone, created_at) VALUES ('local', '我', 'Asia/Shanghai', ?)",
                (now(),),
            )
    finally:
        conn.close()


def get_owner_id() -> str:
    return "local"


def next_ulid() -> str:
    return ulid()
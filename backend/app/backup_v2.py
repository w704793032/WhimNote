"""WhimNote v0.6 助理数据 JSONL v2 备份导出 / 导入。

格式：
- 首行 header：{"type":"whimnote-backup","version":2,"exported_at":<UTC epoch 秒>,"app_version":"0.6.0"}
- 其后每行一条数据库行：{"type":"row","table":"<表名>","data":{<原始列>: <值>}}
- data 保留数据库原始列（*_json 列仍是 JSON 字符串），ID 原样保留，不做 ID 重映射。

导出范围（按 FK 安全顺序；父表在前、子表在后）：
    message（仅 capture_session_id IS NULL 的独立/收件箱消息）
    -> task -> trip -> trip_version -> calendar_event -> memory_item -> agent_thread
    -> reminder -> reminder_delivery -> briefing -> change_set -> agent_message

不导出：
- 会话/纪要相关表（capture_session / 会话 message / attachment / summary / export / job / llm_call ...）：
  它们仍由 session JSONL v1（/api/sessions/{id}/export/jsonl）负责。
- search_doc / search_fts：派生索引。导入后若 app.memory.index.rebuild_all 可用会尝试重建，失败忽略。

导入：
- import_backup(jsonl, mode="skip") -> {imported, skipped, total, imported_total, skipped_total,
  mode, removed, removed_total, search_index_rebuilt}
- skip（默认）：INSERT OR IGNORE；已存在（同 ID）/自然唯一键冲突的行跳过而不覆盖。
  注意 SQLite 的 OR IGNORE 也会吞掉 NOT NULL/CHECK 错误；实现里对 rowcount=0 的行会再用普通
  INSERT 诊断，仅 UNIQUE 冲突（同 ID 或自然唯一键）按 skip 计，其他约束错误一律 400 并回滚。
- replace：在同一事务内先清空上述 12 张表（message 仅清独立消息；会话数据与其他表不动），
  再按备份导入。任何校验/约束错误都会整批回滚，不做部分导入。
- 错误抛 BackupImportError（导出/API 映射为 400；message 带出错行号）。
  超出大小/行数上限抛 BackupTooLargeError（API 映射为 413）。
"""

from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
from typing import Any

from .config import APP_VERSION
from .db import now, read_conn, write_tx

logger = logging.getLogger("whimnote.backup_v2")

BACKUP_TYPE = "whimnote-backup"
BACKUP_VERSION = 2
BACKUP_FILENAME = "whimnote-backup-v2.jsonl"
BACKUP_MEDIA_TYPE = "application/x-ndjson"

# 单次导入最多接受的数据行数（不含 header / 空行）；防御异常大文件。
MAX_IMPORT_ROWS = 50_000

VALID_MODES = ("skip", "replace")


class BackupImportError(ValueError):
    """JSONL v2 备份无法解析 / 校验失败 / 违反数据库约束（API 应映射为 400）。"""


class BackupTooLargeError(BackupImportError):
    """备份数据行数超过 MAX_IMPORT_ROWS 上限（API 应映射为 413）。"""


# 导出、导入共用的 FK 安全表顺序。message 仅导出 capture_session_id IS NULL 的行。
EXPORT_TABLES: tuple[str, ...] = (
    "message",
    "task",
    "trip",
    "trip_version",
    "calendar_event",
    "memory_item",
    "agent_thread",
    "reminder",
    "reminder_delivery",
    "briefing",
    "change_set",
    "agent_message",
)

_EXPORT_TABLE_SET = frozenset(EXPORT_TABLES)

# 导出查询：同一张表内也给出确定性顺序，方便 diff 与测试。
_EXPORT_QUERIES: dict[str, str] = {
    "message": "SELECT * FROM message WHERE capture_session_id IS NULL ORDER BY created_at, id",
    "task": 'SELECT * FROM "task" ORDER BY created_at, id',
    "trip": 'SELECT * FROM "trip" ORDER BY created_at, id',
    "trip_version": 'SELECT * FROM "trip_version" ORDER BY trip_id, version, id',
    "calendar_event": 'SELECT * FROM "calendar_event" ORDER BY start_at, id',
    "memory_item": 'SELECT * FROM "memory_item" ORDER BY created_at, id',
    "agent_thread": 'SELECT * FROM "agent_thread" ORDER BY created_at, id',
    "reminder": 'SELECT * FROM "reminder" ORDER BY created_at, id',
    "reminder_delivery": 'SELECT * FROM "reminder_delivery" ORDER BY reminder_id, occurrence_at, channel, id',
    "briefing": 'SELECT * FROM "briefing" ORDER BY created_at, id',
    "change_set": 'SELECT * FROM "change_set" ORDER BY created_at, id',
    "agent_message": 'SELECT * FROM "agent_message" ORDER BY thread_id, created_at, id',
}

# replace 模式的清空顺序：子表先删、父表后删（FK / 软引用都安全）。
# change_set 的 thread_id / message_id 为软引用，因此先于 agent_thread / message 清空。
_REPLACE_DELETE_ORDER: tuple[str, ...] = (
    "reminder_delivery",
    "reminder",
    "agent_message",
    "change_set",
    "agent_thread",
    "trip_version",
    "trip",
    "calendar_event",
    "task",
    "memory_item",
    "briefing",
    "message",
)


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _as_text(raw: Any) -> str:
    if isinstance(raw, (bytes, bytearray)):
        try:
            return bytes(raw).decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise BackupImportError("导入内容不是有效的 UTF-8 文本") from exc
    if isinstance(raw, str):
        return raw
    raise BackupImportError("导入内容格式不正确，应为 JSONL 文本")


def _normalize_mode(mode: Any) -> str:
    if mode is None:
        return "skip"
    if not isinstance(mode, str):
        raise BackupImportError("mode 仅支持 'skip' 或 'replace'")
    normalized = mode.strip().lower() or "skip"
    if normalized not in VALID_MODES:
        raise BackupImportError(f"不支持的导入模式 {mode!r}：mode 仅支持 'skip' 或 'replace'")
    return normalized


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------

def export_backup() -> str:
    """导出 v0.6 新域数据为 JSONL v2 文本（首行 header，其后逐行 row）。

    使用单一读事务读取全部表，保证多表快照一致；不修改数据库。
    """
    header = {
        "type": BACKUP_TYPE,
        "version": BACKUP_VERSION,
        "exported_at": now(),
        "app_version": APP_VERSION,
    }
    lines: list[str] = [_dumps(header)]
    with read_conn() as conn:
        conn.execute("BEGIN")
        try:
            for table in EXPORT_TABLES:
                rows = conn.execute(_EXPORT_QUERIES[table]).fetchall()
                for row in rows:
                    lines.append(_dumps({"type": "row", "table": table, "data": dict(row)}))
        finally:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 解析与校验（不访问数据库、不写库）
# ---------------------------------------------------------------------------

def _parse_backup(raw_text: Any) -> tuple[list[tuple[int, str, dict[str, Any]]], dict[str, int], int]:
    """解析并校验 JSONL v2 文本。

    返回 (records, unknown_skipped, total_rows)：
    - records: [(原始行号, table, data), ...] 仅包含已知表的行；
    - unknown_skipped: 未知 table 的跳过计数（键为备份里的 table 名）；
    - total_rows: 备份里 row 行总数（含未知 table）。
    任何格式错误抛 BackupImportError，message 带原始行号。
    """
    text = _as_text(raw_text).lstrip("\ufeff")
    if not text.strip():
        raise BackupImportError("导入内容为空，请选择 WhimNote 备份 v2 的 JSONL 文件")

    records: list[tuple[int, str, dict[str, Any]]] = []
    unknown_skipped: dict[str, int] = {}
    total_rows = 0
    header_seen = False

    for line_no, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            item = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise BackupImportError(f"第 {line_no} 行不是有效的 JSON：{exc.msg}") from exc
        if not isinstance(item, dict):
            raise BackupImportError(f"第 {line_no} 行不是 JSON 对象")

        kind = item.get("type")
        if not header_seen:
            if kind != BACKUP_TYPE:
                if kind == "session":
                    raise BackupImportError(
                        f"第 {line_no} 行：这是会话 JSONL v1 备份（type=session），请使用 POST /api/sessions/import 导入；"
                        "备份 v2 首行应为 type=whimnote-backup 的头部"
                    )
                raise BackupImportError(
                    f"第 {line_no} 行：备份首行必须是 type=whimnote-backup 的头部（实际 type={kind!r}）"
                )
            version = item.get("version")
            if isinstance(version, bool) or not isinstance(version, int) or version != BACKUP_VERSION:
                if version is None:
                    raise BackupImportError(
                        f"第 {line_no} 行：备份头部缺少 version（仅支持 version {BACKUP_VERSION}）"
                    )
                raise BackupImportError(
                    f"第 {line_no} 行：不支持的备份版本 {version!r}（仅支持 version {BACKUP_VERSION}）"
                )
            header_seen = True
            continue

        if kind != "row":
            if kind == BACKUP_TYPE:
                raise BackupImportError(f"第 {line_no} 行：出现重复的备份头部（只允许首行一个 header）")
            raise BackupImportError(f"第 {line_no} 行：未知的记录类型 {kind!r}（应为 'row'）")

        table = item.get("table")
        if not isinstance(table, str) or not table.strip():
            raise BackupImportError(f"第 {line_no} 行：row 缺少有效的 table 名")
        table = table.strip()

        data = item.get("data")
        if not isinstance(data, dict):
            raise BackupImportError(f"第 {line_no} 行（table={table}）：data 必须是 JSON 对象")

        total_rows += 1
        if total_rows > MAX_IMPORT_ROWS:
            raise BackupTooLargeError(
                f"第 {line_no} 行：备份数据行数超过上限 {MAX_IMPORT_ROWS} 行，已拒绝导入"
            )

        if table not in _EXPORT_TABLE_SET:
            # 未知 table：向前兼容，跳过并计数；不校验其 data 内部结构。
            unknown_skipped[table] = unknown_skipped.get(table, 0) + 1
            continue

        row_id = data.get("id")
        if not isinstance(row_id, str) or not row_id.strip():
            raise BackupImportError(
                f"第 {line_no} 行（table={table}）：data.id 必须是非空字符串（备份应保留原始 ID）"
            )

        for key, value in data.items():
            if isinstance(value, (dict, list)):
                raise BackupImportError(
                    f"第 {line_no} 行（table={table}, id={row_id}）：字段 {key!r} 必须是标量（字符串/数字/null），不能是对象或数组"
                )

        records.append((line_no, table, data))

    if not header_seen:  # 理论上已被「内容为空」拦住，保留防御。
        raise BackupImportError("第 1 行：缺少 type=whimnote-backup 的备份头部")
    return records, unknown_skipped, total_rows


# ---------------------------------------------------------------------------
# 导入
# ---------------------------------------------------------------------------

def _table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    return [str(row[1]) for row in rows]


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return row is not None


def _try_rebuild_memory_index() -> bool:
    """导入后尽力重建派生检索索引；memory.index 不存在或重建失败都不算导入失败。"""
    try:
        from .memory import index as memory_index
    except Exception:
        logger.info("memory.index 不可用，跳过导入后的检索索引重建")
        return False
    try:
        rebuild_all = getattr(memory_index, "rebuild_all", None)
        if not callable(rebuild_all):
            logger.warning("memory.index 缺少 rebuild_all，跳过导入后的检索索引重建")
            return False
        count = rebuild_all()
        logger.info("备份导入后已重建检索索引：%s 条", count)
        return True
    except Exception:
        logger.warning("备份导入后重建检索索引失败（已忽略）", exc_info=True)
        return False


def import_backup(jsonl: str, mode: str = "skip") -> dict[str, Any]:
    """导入 JSONL v2 备份；保留原 ID，默认跳过已存在行。

    参数：
    - jsonl: JSONL v2 文本（首行 header + row 行；也可传 UTF-8 bytes）。
    - mode: "skip"（默认）或 "replace"。

    返回：
    - imported: {table: 实际插入行数}（仅非零表）
    - skipped: {table: 跳过行数}（已存在/唯一键冲突/未知 table；仅非零项）
    - total: 备份中的 row 行总数（= imported_total + skipped_total，含未知 table）
    - imported_total / skipped_total / removed / removed_total
    - mode: 规范化后的模式
    - search_index_rebuilt: 是否在导入后成功调用 memory.index.rebuild_all()

    校验/约束错误抛 BackupImportError（带出错行号），整笔事务回滚。
    """
    normalized_mode = _normalize_mode(mode)
    text = _as_text(jsonl)
    records, unknown_skipped, total_rows = _parse_backup(text)

    imported_counts: dict[str, int] = {}
    skipped_counts: dict[str, int] = dict(unknown_skipped)
    removed_counts: dict[str, int] = {}

    with write_tx() as conn:
        columns_by_table: dict[str, list[str]] = {}
        for table in EXPORT_TABLES:
            if not _table_exists(conn, table):
                raise BackupImportError(
                    f"目标数据库缺少 v0.6 数据表 {table}；请先启动新版 WhimNote 完成数据库迁移"
                )
            columns_by_table[table] = _table_columns(conn, table)

        if normalized_mode == "replace":
            for table in _REPLACE_DELETE_ORDER:
                if table == "message":
                    cur = conn.execute("DELETE FROM message WHERE capture_session_id IS NULL")
                else:
                    cur = conn.execute(f'DELETE FROM "{table}"')
                if cur.rowcount and cur.rowcount > 0:
                    removed_counts[table] = int(cur.rowcount)

        for line_no, table, data in records:
            columns = columns_by_table[table]
            allowed = set(columns)
            unknown_columns = sorted(key for key in data if key not in allowed)
            if unknown_columns:
                raise BackupImportError(
                    f"第 {line_no} 行（table={table}, id={data.get('id')}）：包含当前表不存在的列 "
                    f"{', '.join(unknown_columns)}（备份与数据库结构不一致？）"
                )
            present = [column for column in columns if column in data]
            quoted = ", ".join(f'"{column}"' for column in present)
            placeholders = ", ".join("?" for _ in present)
            sql = f'INSERT OR IGNORE INTO "{table}" ({quoted}) VALUES ({placeholders})'
            values = tuple(data[column] for column in present)
            try:
                cur = conn.execute(sql, values)
            except sqlite3.Error as exc:
                raise BackupImportError(
                    f"第 {line_no} 行（table={table}, id={data.get('id')}）：写入失败，"
                    f"已回滚本次导入：{exc}"
                ) from exc
            if cur.rowcount == 1:
                imported_counts[table] = imported_counts.get(table, 0) + 1
                continue
            # SQLite 的 INSERT OR IGNORE 除了唯一性冲突，也会静默忽略 NOT NULL / CHECK 违约。
            # 因此 rowcount=0 时用不带 OR IGNORE 的同一条 INSERT 诊断原因：
            # - UNIQUE constraint failed：同 ID 已存在，或与自然唯一键（如 briefing 的
            #   owner/kind/date_key）冲突 → 按 skip 计，不覆盖旧数据；
            # - NOT NULL / CHECK / FOREIGN KEY 等：属于坏数据 → 400 并整批回滚。
            plain_sql = f'INSERT INTO "{table}" ({quoted}) VALUES ({placeholders})'
            try:
                conn.execute(plain_sql, values)
            except sqlite3.IntegrityError as exc:
                if str(exc).startswith("UNIQUE constraint failed:"):
                    skipped_counts[table] = skipped_counts.get(table, 0) + 1
                else:
                    raise BackupImportError(
                        f"第 {line_no} 行（table={table}, id={data.get('id')}）：写入失败，"
                        f"已回滚本次导入：{exc}"
                    ) from exc
            except sqlite3.Error as exc:
                raise BackupImportError(
                    f"第 {line_no} 行（table={table}, id={data.get('id')}）：写入失败，"
                    f"已回滚本次导入：{exc}"
                ) from exc
            else:
                # 防御：极端情况下 OR IGNORE 未插入而普通 INSERT 成功，按实际插入计。
                imported_counts[table] = imported_counts.get(table, 0) + 1

    imported = {table: imported_counts[table] for table in EXPORT_TABLES if imported_counts.get(table)}
    skipped: dict[str, int] = {}
    for table in EXPORT_TABLES:
        if skipped_counts.get(table):
            skipped[table] = skipped_counts[table]
    for table in sorted(key for key in skipped_counts if key not in _EXPORT_TABLE_SET):
        skipped[table] = skipped_counts[table]
    removed = {table: removed_counts[table] for table in _REPLACE_DELETE_ORDER if removed_counts.get(table)}

    imported_total = sum(imported.values())
    skipped_total = sum(skipped.values())
    removed_total = sum(removed.values())
    # 每次成功提交导入后都尽力重建派生检索索引（即便全部 skipped / 空备份，也无副作用）；
    # memory.index 不可用或重建失败都不算导入失败。
    search_index_rebuilt = _try_rebuild_memory_index()

    return {
        "mode": normalized_mode,
        "imported": imported,
        "skipped": skipped,
        "total": total_rows,
        "imported_total": imported_total,
        "skipped_total": skipped_total,
        "removed": removed,
        "removed_total": removed_total,
        "search_index_rebuilt": search_index_rebuilt,
    }

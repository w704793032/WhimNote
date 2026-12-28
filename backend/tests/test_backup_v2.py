"""v0.6 助理数据 JSONL v2 备份测试：导出 / 导入 / API / 边界与 limits。

隔离策略：
- 绝大多数用例在 pytest tmp_path 下各自新建 SQLite（直接执行 app/schema.sql），
  用 monkeypatch 把 backup_v2.read_conn / write_tx 指向该临时库；不触碰 conftest 共享测试库，
  也绝不接触 backend/data 或生产 DB。
- 最后一条用例使用 conftest 已隔离的共享测试库（DATABASE_PATH 指向临时目录）走真实 db.py 连接，
  只插入、导出并清理自己的带前缀行，验证与 db 模块的集成。
- 导入后的 memory.index.rebuild_all 钩子默认被 no-op 替换，避免临时库用例触发共享库重建；
  专门的用例用假模块验证调用与失败容忍。
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import sys
import time
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import api_backup, backup_v2, db
from app.config import APP_VERSION

OWNER = "local"
BASE = 1_770_000_000
SCHEMA_SQL = Path(backup_v2.__file__).with_name("schema.sql").read_text(encoding="utf-8")

# 在 fixture 打桩之前保存真实重建钩子，专用于重建相关用例。
_REAL_REBUILD = backup_v2._try_rebuild_memory_index
_MISSING = object()

EXPECTED_SEED_COUNTS = {
    "message": 2,
    "task": 2,
    "trip": 1,
    "trip_version": 2,
    "calendar_event": 2,
    "memory_item": 2,
    "agent_thread": 2,
    "reminder": 2,
    "reminder_delivery": 2,
    "briefing": 2,
    "change_set": 2,
    "agent_message": 3,
}
TOTAL_ROWS = sum(EXPECTED_SEED_COUNTS.values())  # 24


# ---------------------------------------------------------------------------
# 隔离临时数据库与 monkeypatch 上下文
# ---------------------------------------------------------------------------

class TempDatabase:
    """指向 tmp_path 下独立 SQLite 文件的最小连接工厂（模仿 db.py 的连接语义）。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._connect()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        return conn

    @contextlib.contextmanager
    def read(self):
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextlib.contextmanager
    def write(self):
        conn = self._connect()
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

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self.read() as conn:
            return conn.execute(sql, params).fetchall()

    def scalar(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        return self.query(sql, params)[0][0]


def _new_database(path: Path) -> TempDatabase:
    """用真实 schema.sql 新建独立 SQLite 并插入 owner=local。"""
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        conn.executescript(SCHEMA_SQL)
        conn.execute(
            "INSERT INTO owner (id, display_name, timezone, created_at) VALUES (?, '我', 'Asia/Shanghai', ?)",
            (OWNER, BASE - 10000),
        )
    finally:
        conn.close()
    return TempDatabase(path)


@pytest.fixture()
def backup_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TempDatabase:
    """每个用例一个全新临时 SQLite；backup_v2 的读写上下文指向它。"""
    handle = _new_database(tmp_path / "backup-v2.db")
    monkeypatch.setattr(backup_v2, "read_conn", handle.read)
    monkeypatch.setattr(backup_v2, "write_tx", handle.write)
    # 默认不真的去调 memory.index.rebuild_all（否则会重建 conftest 共享库，且依赖其他 agent 进度）。
    monkeypatch.setattr(backup_v2, "_try_rebuild_memory_index", lambda: False)
    return handle


@pytest.fixture()
def api_client(backup_db: TempDatabase) -> TestClient:
    """自建 FastAPI app 仅挂 api_backup.router（不依赖 main.py 是否已挂载、也不启动 lifespan）。"""
    app = FastAPI()
    app.include_router(api_backup.router)
    with TestClient(app) as client:
        yield client


def _use_database(handle: TempDatabase, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup_v2, "read_conn", handle.read)
    monkeypatch.setattr(backup_v2, "write_tx", handle.write)


# ---------------------------------------------------------------------------
# 数据构造 / 快照 / JSONL 小工具
# ---------------------------------------------------------------------------

def _insert_rows(handle: TempDatabase, table: str, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    with handle.write() as conn:
        columns = [str(row[1]) for row in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]
        for data in rows:
            keys = [column for column in columns if column in data]
            columns_sql = ", ".join(f'"{column}"' for column in keys)
            marks = ", ".join("?" for _ in keys)
            conn.execute(
                f'INSERT INTO "{table}" ({columns_sql}) VALUES ({marks})',
                [data[column] for column in keys],
            )


def _seed_full(handle: TempDatabase) -> None:
    """插入 12 张表（24 行 v2 数据）+ 会话/会话消息/派生 search_doc（不应被导出）。"""
    _insert_rows(handle, "capture_session", [
        {"id": "CS-BK-1", "owner_id": OWNER, "title": "备份测试会话", "status": "active",
         "started_at": BASE + 1000, "created_at": BASE + 1000, "updated_at": BASE + 1000},
    ])
    _insert_rows(handle, "message", [
        {"id": "MSG-BK-SESSION-1", "owner_id": OWNER, "capture_session_id": "CS-BK-1", "seq": 1,
         "client_msg_id": "cmsg-bk-session-1", "role": "user", "kind": "text",
         "text": "会话内部消息（不应进入 v2 备份）", "derived_text": "", "source_url": "",
         "source_title": "", "inbox_state": "kept", "status": "ready",
         "created_at": BASE + 50, "updated_at": BASE + 50},
        {"id": "MSG-BK-INBOX-1", "owner_id": OWNER, "capture_session_id": None, "seq": None,
         "client_msg_id": "cmsg-bk-inbox-1", "role": "user", "kind": "text",
         "text": "周三前续签合同，记得带合同附件。", "derived_text": "", "source_url": "",
         "source_title": "", "inbox_state": "new", "status": "ready",
         "created_at": BASE + 100, "updated_at": BASE + 120},
        {"id": "MSG-BK-INBOX-2", "owner_id": OWNER, "capture_session_id": None, "seq": None,
         "client_msg_id": None, "role": "user", "kind": "text",
         "text": "收藏：周末杭州天气", "derived_text": "晴，8-15℃", "source_url": "https://example.com/hz",
         "source_title": "杭州周末天气", "inbox_state": "archived", "status": "ready",
         "created_at": BASE + 200, "updated_at": BASE + 220},
    ])
    _insert_rows(handle, "task", [
        {"id": "TASK-BK-1", "owner_id": OWNER, "title": "提交季度报告", "detail": "含图表与附件",
         "kind": "task", "status": "todo", "priority": 2, "due_at": BASE + 86400,
         "counterparty": "", "project": "Q4 复盘",
         "source_refs_json": '[{"type":"message","id":"MSG-BK-INBOX-1"}]',
         "created_at": BASE + 300, "updated_at": BASE + 310, "completed_at": None},
        {"id": "TASK-BK-2", "owner_id": OWNER, "title": "答应同事评审方案", "detail": "",
         "kind": "promise", "status": "done", "priority": 1, "due_at": BASE + 172800,
         "counterparty": "王同事", "project": "", "source_refs_json": "[]",
         "created_at": BASE + 320, "updated_at": BASE + 330, "completed_at": BASE + 330},
    ])
    _insert_rows(handle, "trip", [
        {"id": "TRIP-BK-1", "owner_id": OWNER, "title": "杭州周末游", "destination": "杭州",
         "departure_city": "上海", "start_date": "2026-01-10", "days": 2, "status": "planned",
         "brief_json": '{"destination":"杭州","days":2,"pace":"balanced"}',
         "source_refs_json": '[{"type":"message","id":"MSG-BK-INBOX-2"}]',
         "current_version": 2, "current_version_id": "TV-BK-2", "applied_version": 0,
         "created_at": BASE + 400, "updated_at": BASE + 480},
    ])
    _insert_rows(handle, "trip_version", [
        {"id": "TV-BK-1", "trip_id": "TRIP-BK-1", "version": 1,
         "itinerary_json": '{"version":1,"day_plans":[{"day":1,"items":[]}]}',
         "reply_md": "初版行程", "message": "帮我规划杭州两日游", "model": "mock-strong",
         "prompt_version": "travel-v1", "created_at": BASE + 410},
        {"id": "TV-BK-2", "trip_id": "TRIP-BK-1", "version": 2,
         "itinerary_json": '{"version":2,"day_plans":[{"day":1,"items":[{"place_name":"西湖"}]}]}',
         "reply_md": "## 调整后的行程", "message": "第二天轻松一点", "model": "mock-strong",
         "prompt_version": "travel-v2", "created_at": BASE + 470},
    ])
    _insert_rows(handle, "calendar_event", [
        {"id": "EV-BK-1", "owner_id": OWNER, "title": "西湖骑行", "start_at": BASE + 2000,
         "end_at": BASE + 5600, "all_day": 0, "timezone": "Asia/Shanghai", "location": "西湖断桥",
         "notes": "带水与防晒", "source_refs_json": '[{"type":"trip","id":"TRIP-BK-1"}]',
         "trip_id": "TRIP-BK-1", "trip_version": 2, "created_at": BASE + 500, "updated_at": BASE + 510},
        {"id": "EV-BK-2", "owner_id": OWNER, "title": "体检", "start_at": BASE + 90000,
         "end_at": BASE + 93600, "all_day": 0, "timezone": "Asia/Shanghai", "location": "市一医院",
         "notes": "", "source_refs_json": "[]", "trip_id": None, "trip_version": None,
         "created_at": BASE + 520, "updated_at": BASE + 520},
    ])
    _insert_rows(handle, "memory_item", [
        {"id": "MEM-BK-1", "owner_id": OWNER, "kind": "preference", "subject": "出行",
         "content": "高铁优先靠窗座位，尽量少走路。", "valid_from": BASE - 1000, "valid_until": None,
         "status": "active", "source_refs_json": "[]", "created_at": BASE + 600, "updated_at": BASE + 600},
        {"id": "MEM-BK-2", "owner_id": OWNER, "kind": "fact", "subject": "工作",
         "content": "周三前需要完成合同续签。", "valid_from": BASE - 2000,
         "valid_until": BASE + 999999, "status": "superseded",
         "source_refs_json": '[{"type":"message","id":"MSG-BK-INBOX-1"}]',
         "created_at": BASE + 610, "updated_at": BASE + 620},
    ])
    _insert_rows(handle, "agent_thread", [
        {"id": "THREAD-BK-1", "owner_id": OWNER, "kind": "assistant", "ref_id": "",
         "title": "助理会话", "state_json": '{"summary":"任务与提醒"}',
         "created_at": BASE + 700, "updated_at": BASE + 750},
        {"id": "THREAD-BK-2", "owner_id": OWNER, "kind": "trip", "ref_id": "TRIP-BK-1",
         "title": "杭州行程对话", "state_json": "{}", "created_at": BASE + 700, "updated_at": BASE + 720},
    ])
    _insert_rows(handle, "change_set", [
        {"id": "CHG-BK-INBOX", "owner_id": OWNER, "origin": "inbox", "status": "pending",
         "title": "建议：创建任务「提交季度报告」", "summary_md": "",
         "items_json": '[{"action":"create","object_type":"task","object_id":null,"after":{"title":"提交季度报告"}}]',
         "source_refs_json": '[{"type":"message","id":"MSG-BK-INBOX-1"}]',
         "thread_id": None, "message_id": "MSG-BK-INBOX-1",
         "idempotency_key": "inbox:MSG-BK-INBOX-1:0:task",
         "created_at": BASE + 800, "resolved_at": None},
        {"id": "CHG-BK-ASSIST", "owner_id": OWNER, "origin": "assistant", "status": "applied",
         "title": "创建任务与提醒", "summary_md": "已创建任务并设置提醒。",
         "items_json": '[{"action":"create","object_type":"task","object_id":"TASK-BK-1","after":{"title":"提交季度报告"}}]',
         "source_refs_json": "[]", "thread_id": "THREAD-BK-1", "message_id": None,
         "idempotency_key": None, "created_at": BASE + 810, "resolved_at": BASE + 815},
    ])
    _insert_rows(handle, "agent_message", [
        {"id": "AM-BK-1", "owner_id": OWNER, "thread_id": "THREAD-BK-1", "role": "user",
         "content_md": "明早提醒我交季度报告", "citations_json": "[]",
         "change_set_ids_json": "[]", "created_at": BASE + 820},
        {"id": "AM-BK-2", "owner_id": OWNER, "thread_id": "THREAD-BK-1", "role": "assistant",
         "content_md": "好的，已创建任务与提醒。 [1]",
         "citations_json": '[{"index":1,"doc_type":"memory","doc_id":"MEM-BK-2","title":"工作"}]',
         "change_set_ids_json": '["CHG-BK-ASSIST"]', "created_at": BASE + 830},
        {"id": "AM-BK-3", "owner_id": OWNER, "thread_id": "THREAD-BK-2", "role": "user",
         "content_md": "去杭州玩两天，别太累。", "citations_json": "[]",
         "change_set_ids_json": "[]", "created_at": BASE + 840},
    ])
    _insert_rows(handle, "reminder", [
        {"id": "REM-BK-1", "owner_id": OWNER, "text": "提醒：明早交季度报告",
         "remind_at": BASE + 43200, "timezone": "Asia/Shanghai", "recurrence_rule": "",
         "task_id": "TASK-BK-1", "event_id": None, "status": "scheduled",
         "next_fire_at": BASE + 43200, "last_fired_at": None, "channels_json": '["in_app"]',
         "source_refs_json": "[]", "created_at": BASE + 900, "updated_at": BASE + 900},
        {"id": "REM-BK-2", "owner_id": OWNER, "text": "每周一上午复盘",
         "remind_at": BASE + 50000, "timezone": "Asia/Shanghai",
         "recurrence_rule": "FREQ=WEEKLY;INTERVAL=1;COUNT=4", "task_id": None,
         "event_id": "EV-BK-1", "status": "done", "next_fire_at": BASE + 70000,
         "last_fired_at": BASE + 50000, "channels_json": '["in_app","email"]',
         "source_refs_json": "[]", "created_at": BASE + 910, "updated_at": BASE + 920},
    ])
    _insert_rows(handle, "reminder_delivery", [
        {"id": "RD-BK-1", "reminder_id": "REM-BK-1", "occurrence_at": BASE + 43200,
         "channel": "in_app", "status": "sent", "attempts": 1, "error": None,
         "sent_at": BASE + 43205, "created_at": BASE + 43205},
        {"id": "RD-BK-2", "reminder_id": "REM-BK-2", "occurrence_at": BASE + 50000,
         "channel": "email", "status": "failed", "attempts": 3, "error": "smtp timeout",
         "sent_at": None, "created_at": BASE + 50010},
    ])
    _insert_rows(handle, "briefing", [
        {"id": "BRF-BK-1", "owner_id": OWNER, "kind": "daily", "date_key": "2026-01-05",
         "content_json": '{"events":[],"tasks_due":[],"tasks_overdue":[],"waiting":[],"pending_changes":[],"reminders":[]}',
         "md": "# 今日简报\n今天有 1 项待办。", "created_at": BASE + 1000, "updated_at": BASE + 1000},
        {"id": "BRF-BK-2", "owner_id": OWNER, "kind": "weekly", "date_key": "2026-01-05",
         "content_json": '{"completed":[],"overdue":[],"waiting":[],"upcoming":[]}',
         "md": "## 本周回顾\n完成 1 项。", "created_at": BASE + 1010, "updated_at": BASE + 1010},
    ])
    # 派生索引：绝不应被导出/导入（见各断言）。
    _insert_rows(handle, "search_doc", [
        {"doc_type": "memory", "doc_id": "MEM-BK-1", "title": "出行偏好",
         "text": "高铁优先靠窗座位，尽量少走路。", "created_at": BASE + 600,
         "source_refs_json": "[]", "updated_at": BASE + 600},
    ])


def _seed_old_minimal(handle: TempDatabase) -> None:
    """replace 目标库里的旧数据：12 张 v2 表各 1 行 + 旧会话/旧会话消息。"""
    _insert_rows(handle, "capture_session", [
        {"id": "CS-OLD-1", "owner_id": OWNER, "title": "旧会话（replace 不应删除）",
         "status": "active", "started_at": BASE - 5000,
         "created_at": BASE - 5000, "updated_at": BASE - 5000},
    ])
    _insert_rows(handle, "message", [
        {"id": "MSG-OLD-SESSION-1", "owner_id": OWNER, "capture_session_id": "CS-OLD-1", "seq": 1,
         "client_msg_id": "cmsg-old-session-1", "role": "user", "kind": "text",
         "text": "旧会话消息", "inbox_state": "kept", "status": "ready",
         "created_at": BASE - 4000, "updated_at": BASE - 4000},
        {"id": "MSG-OLD-1", "owner_id": OWNER, "capture_session_id": None,
         "role": "user", "kind": "text", "text": "旧收件箱记录", "inbox_state": "new",
         "status": "ready", "created_at": BASE - 3000, "updated_at": BASE - 3000},
    ])
    _insert_rows(handle, "task", [
        {"id": "TASK-OLD-1", "owner_id": OWNER, "title": "旧任务",
         "created_at": BASE - 2000, "updated_at": BASE - 2000},
    ])
    _insert_rows(handle, "trip", [
        {"id": "TRIP-OLD-1", "owner_id": OWNER, "title": "旧行程",
         "created_at": BASE - 2000, "updated_at": BASE - 2000},
    ])
    _insert_rows(handle, "trip_version", [
        {"id": "TV-OLD-1", "trip_id": "TRIP-OLD-1", "version": 1,
         "itinerary_json": "{}", "created_at": BASE - 1900},
    ])
    _insert_rows(handle, "calendar_event", [
        {"id": "EV-OLD-1", "owner_id": OWNER, "title": "旧日程", "start_at": BASE,
         "end_at": BASE + 60, "created_at": BASE - 1000, "updated_at": BASE - 1000},
    ])
    _insert_rows(handle, "memory_item", [
        {"id": "MEM-OLD-1", "owner_id": OWNER, "content": "旧记忆",
         "created_at": BASE - 1000, "updated_at": BASE - 1000},
    ])
    _insert_rows(handle, "agent_thread", [
        {"id": "THREAD-OLD-1", "owner_id": OWNER, "title": "旧线程",
         "created_at": BASE - 1000, "updated_at": BASE - 1000},
    ])
    _insert_rows(handle, "change_set", [
        {"id": "CHG-OLD-1", "owner_id": OWNER, "message_id": "MSG-OLD-1",
         "created_at": BASE - 1000},
    ])
    _insert_rows(handle, "agent_message", [
        {"id": "AM-OLD-1", "owner_id": OWNER, "thread_id": "THREAD-OLD-1", "role": "user",
         "content_md": "旧助理消息", "created_at": BASE - 900},
    ])
    _insert_rows(handle, "reminder", [
        {"id": "REM-OLD-1", "owner_id": OWNER, "text": "旧提醒", "remind_at": BASE,
         "next_fire_at": BASE, "task_id": "TASK-OLD-1",
         "created_at": BASE - 800, "updated_at": BASE - 800},
    ])
    _insert_rows(handle, "reminder_delivery", [
        {"id": "RD-OLD-1", "reminder_id": "REM-OLD-1", "occurrence_at": BASE,
         "channel": "in_app", "status": "sent", "created_at": BASE - 700},
    ])
    _insert_rows(handle, "briefing", [
        {"id": "BRF-OLD-1", "owner_id": OWNER, "kind": "daily", "date_key": "2025-12-31",
         "created_at": BASE - 600, "updated_at": BASE - 600},
    ])


def _snapshot_v2(handle: TempDatabase) -> dict[str, dict[str, dict[str, Any]]]:
    """{table: {id: 完整行 dict}}；message 仅独立消息（capture_session_id IS NULL）。"""
    snapshot: dict[str, dict[str, dict[str, Any]]] = {}
    for table in backup_v2.EXPORT_TABLES:
        if table == "message":
            rows = handle.query(
                "SELECT * FROM message WHERE capture_session_id IS NULL ORDER BY created_at, id"
            )
        else:
            rows = handle.query(f'SELECT * FROM "{table}" ORDER BY id')
        snapshot[table] = {str(row["id"]): dict(row) for row in rows}
    return snapshot


def _counts(handle: TempDatabase) -> dict[str, int]:
    """每张导出表当前行数（message 只数独立消息）。"""
    result: dict[str, int] = {}
    for table in backup_v2.EXPORT_TABLES:
        if table == "message":
            result[table] = int(handle.scalar(
                "SELECT COUNT(*) FROM message WHERE capture_session_id IS NULL"
            ))
        else:
            result[table] = int(handle.scalar(f'SELECT COUNT(*) FROM "{table}"'))
    return result


def _clear_v2(handle: TempDatabase) -> None:
    """清空 12 张 v2 表（仅独立消息）+ 派生 search_doc；保留会话/会话消息。"""
    with handle.write() as conn:
        for table in (
            "reminder_delivery", "reminder", "agent_message", "change_set", "agent_thread",
            "trip_version", "trip", "calendar_event", "task", "memory_item", "briefing",
        ):
            conn.execute(f'DELETE FROM "{table}"')
        conn.execute("DELETE FROM message WHERE capture_session_id IS NULL")
        conn.execute("DELETE FROM search_doc")


def _split_export(text: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    assert isinstance(text, str) and text.endswith("\n"), "JSONL 应以换行结尾"
    lines = text.splitlines()
    header = json.loads(lines[0])
    rows = [json.loads(line) for line in lines[1:] if line.strip()]
    return header, rows


def _export_by_table(row_objects: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
    grouped: dict[str, dict[str, dict[str, Any]]] = {}
    for obj in row_objects:
        grouped.setdefault(obj["table"], {})[obj["data"]["id"]] = obj["data"]
    return grouped


def _dumps_line(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _header_line(**overrides: Any) -> str:
    header: dict[str, Any] = {
        "type": "whimnote-backup",
        "version": 2,
        "exported_at": BASE,
        "app_version": "0.6.0",
    }
    for key, value in overrides.items():
        if value is _MISSING:
            header.pop(key, None)
        else:
            header[key] = value
    return _dumps_line(header)


def _row_line(table: str, data: dict[str, Any]) -> str:
    return _dumps_line({"type": "row", "table": table, "data": data})


def _backup_text(*lines: str) -> str:
    return "\n".join([_header_line(), *lines]) + "\n"


def _task_data(row_id: str = "TASK-ERR-1", **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": row_id, "owner_id": OWNER, "title": "合法任务", "detail": "", "kind": "task",
        "status": "todo", "priority": 1, "due_at": None, "counterparty": "", "project": "",
        "source_refs_json": "[]", "created_at": BASE, "updated_at": BASE, "completed_at": None,
    }
    for key, value in overrides.items():
        if value is _MISSING:
            data.pop(key, None)
        else:
            data[key] = value
    return data


def _briefing_data(row_id: str = "BRF-DUP-1", **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": row_id, "owner_id": OWNER, "kind": "daily", "date_key": "2026-02-01",
        "content_json": "{}", "md": "", "created_at": BASE, "updated_at": BASE,
    }
    data.update(overrides)
    return data


def _agent_message_data(row_id: str = "AM-ERR-1", **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": row_id, "owner_id": OWNER, "thread_id": "THREAD-NOT-EXIST", "role": "user",
        "content_md": "测试消息", "citations_json": "[]", "change_set_ids_json": "[]",
        "created_at": BASE,
    }
    data.update(overrides)
    return data


# ===========================================================================
# 1. 导出：header / 范围 / 顺序 / 列
# ===========================================================================

def test_export_header_scope_order_and_columns(backup_db: TempDatabase) -> None:
    _seed_full(backup_db)
    expected = _snapshot_v2(backup_db)
    assert {table: len(rows) for table, rows in expected.items()} == EXPECTED_SEED_COUNTS
    assert sum(EXPECTED_SEED_COUNTS.values()) == TOTAL_ROWS == 24
    # 派生 search_doc 确实存在，但不应被导出。
    assert backup_db.scalar("SELECT COUNT(*) FROM search_doc") == 1

    text = backup_v2.export_backup()
    assert text.endswith("\n")
    header, row_objects = _split_export(text)

    assert header["type"] == "whimnote-backup"
    assert header["version"] == 2
    assert type(header["version"]) is int
    assert header["app_version"] == "0.6.0" == APP_VERSION
    assert isinstance(header["exported_at"], int) and not isinstance(header["exported_at"], bool)
    assert abs(header["exported_at"] - time.time()) < 300
    assert set(header) == {"type", "version", "exported_at", "app_version"}

    assert len(row_objects) == TOTAL_ROWS
    assert all(set(obj) == {"type", "table", "data"} for obj in row_objects)
    assert all(obj["type"] == "row" for obj in row_objects)

    # 表块按契约的 FK 安全顺序连续出现（每个表只出现一段）。
    table_order = list(dict.fromkeys(obj["table"] for obj in row_objects))
    assert table_order == list(backup_v2.EXPORT_TABLES)
    positions: dict[str, list[int]] = {}
    for index, obj in enumerate(row_objects):
        positions.setdefault(obj["table"], []).append(index)
    for table, indexes in positions.items():
        assert indexes == list(range(indexes[0], indexes[-1] + 1)), table

    # 关键依赖顺序：父表在子表之前。
    first = {table: indexes[0] for table, indexes in positions.items()}
    for before, after in (
        ("task", "reminder"),
        ("calendar_event", "reminder"),
        ("trip", "trip_version"),
        ("reminder", "reminder_delivery"),
        ("agent_thread", "agent_message"),
        ("message", "change_set"),
        ("agent_thread", "change_set"),
        ("task", "change_set"),
        ("change_set", "agent_message"),
    ):
        assert first[before] < first[after], (before, after)

    # 数据完整且为原始列（列顺序同 schema）；与数据库快照逐行相等。
    exported = _export_by_table(row_objects)
    assert exported == expected
    with backup_db.read() as conn:
        columns = {
            table: [str(row[1]) for row in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]
            for table in backup_v2.EXPORT_TABLES
        }
    for obj in row_objects:
        assert list(obj["data"].keys()) == columns[obj["table"]]

    # 范围：不含会话/会话消息，也不含派生 search_doc。
    assert "search_doc" not in table_order
    assert "capture_session" not in table_order
    assert "MSG-BK-SESSION-1" not in exported["message"]
    assert set(exported["message"]) == {"MSG-BK-INBOX-1", "MSG-BK-INBOX-2"}
    # JSON 列保持原始 JSON 字符串（不做解析）。
    assert isinstance(exported["task"]["TASK-BK-1"]["source_refs_json"], str)
    assert json.loads(exported["task"]["TASK-BK-1"]["source_refs_json"]) == [
        {"type": "message", "id": "MSG-BK-INBOX-1"}
    ]
    # 文本为 UTF-8 中文直出（ensure_ascii=False）。
    assert "周三前续签合同" in text

    # 再次导出：除 exported_at 外逐行一致（确定性排序）。
    header2, row_objects2 = _split_export(backup_v2.export_backup())
    assert row_objects2 == row_objects
    assert header2["version"] == 2 and header2["app_version"] == "0.6.0"


# ===========================================================================
# 2. 往返：导出 → 清空 v2 表 → 导入 → 校验数据 / ID / 关系
# ===========================================================================

def test_roundtrip_clear_and_import_restores_ids_and_relations(backup_db: TempDatabase) -> None:
    _seed_full(backup_db)
    expected = _snapshot_v2(backup_db)
    text = backup_v2.export_backup()

    _clear_v2(backup_db)
    assert all(value == 0 for value in _counts(backup_db).values())
    # 只清了独立 message 与 v2 表；会话/会话消息仍在，可据此确认导入不会带出/覆盖会话。
    assert backup_db.scalar("SELECT COUNT(*) FROM capture_session") == 1
    assert backup_db.scalar("SELECT COUNT(*) FROM message") == 1
    assert backup_db.scalar("SELECT COUNT(*) FROM search_doc") == 0

    stats = backup_v2.import_backup(text)
    assert stats["mode"] == "skip"
    assert stats["imported"] == dict(EXPECTED_SEED_COUNTS)
    assert stats["skipped"] == {}
    assert stats["total"] == TOTAL_ROWS == 24
    assert stats["imported_total"] == TOTAL_ROWS
    assert stats["skipped_total"] == 0
    assert stats["removed"] == {}
    assert stats["removed_total"] == 0
    assert stats["search_index_rebuilt"] is False  # fixture 将重建钩子替换为 no-op

    # 数据、ID、所有列原样恢复。
    assert _snapshot_v2(backup_db) == expected
    with backup_db.read() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    # 逻辑关系（软引用）逐项核对。
    tasks = {str(r["id"]): dict(r) for r in backup_db.query("SELECT * FROM task")}
    reminders = {str(r["id"]): dict(r) for r in backup_db.query("SELECT * FROM reminder")}
    events = {str(r["id"]): dict(r) for r in backup_db.query("SELECT * FROM calendar_event")}
    trips = {str(r["id"]): dict(r) for r in backup_db.query("SELECT * FROM trip")}
    versions = {str(r["id"]): dict(r) for r in backup_db.query("SELECT * FROM trip_version")}
    threads = {str(r["id"]): dict(r) for r in backup_db.query("SELECT * FROM agent_thread")}
    messages = {str(r["id"]): dict(r) for r in backup_db.query("SELECT * FROM agent_message")}
    changes = {str(r["id"]): dict(r) for r in backup_db.query("SELECT * FROM change_set")}
    deliveries = {str(r["id"]): dict(r) for r in backup_db.query("SELECT * FROM reminder_delivery")}

    assert reminders["REM-BK-1"]["task_id"] == "TASK-BK-1" and "TASK-BK-1" in tasks
    assert reminders["REM-BK-2"]["event_id"] == "EV-BK-1" and "EV-BK-1" in events
    assert deliveries["RD-BK-1"]["reminder_id"] == "REM-BK-1" and "REM-BK-1" in reminders
    assert deliveries["RD-BK-2"]["reminder_id"] == "REM-BK-2"
    assert events["EV-BK-1"]["trip_id"] == "TRIP-BK-1" and "TRIP-BK-1" in trips
    assert events["EV-BK-1"]["trip_version"] == 2 and versions["TV-BK-2"]["version"] == 2
    assert trips["TRIP-BK-1"]["current_version_id"] == "TV-BK-2"
    assert versions["TV-BK-1"]["trip_id"] == versions["TV-BK-2"]["trip_id"] == "TRIP-BK-1"
    assert messages["AM-BK-1"]["thread_id"] in threads
    assert messages["AM-BK-2"]["thread_id"] == "THREAD-BK-1"
    assert messages["AM-BK-3"]["thread_id"] == "THREAD-BK-2"
    assert threads["THREAD-BK-2"]["ref_id"] == "TRIP-BK-1"
    assert json.loads(messages["AM-BK-2"]["change_set_ids_json"]) == ["CHG-BK-ASSIST"]
    assert "CHG-BK-ASSIST" in changes and changes["CHG-BK-ASSIST"]["thread_id"] == "THREAD-BK-1"
    assert changes["CHG-BK-INBOX"]["message_id"] == "MSG-BK-INBOX-1"
    assert "MSG-BK-INBOX-1" in expected["message"]
    assert changes["CHG-BK-INBOX"]["idempotency_key"] == "inbox:MSG-BK-INBOX-1:0:task"

    # 会话/会话消息没有因为导出/导入而改变；search_doc（派生）没有被导入恢复。
    assert backup_db.scalar("SELECT COUNT(*) FROM message") == 3
    assert backup_db.scalar("SELECT title FROM capture_session WHERE id='CS-BK-1'") == "备份测试会话"
    assert backup_db.scalar("SELECT COUNT(*) FROM search_doc") == 0

    # 再导出与首次导出的数据行一致（不含 exported_at）。
    _, again_rows = _split_export(backup_v2.export_backup())
    assert _export_by_table(again_rows) == expected


def test_import_into_fresh_second_database_preserves_ids(
    backup_db: TempDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_full(backup_db)
    expected = _snapshot_v2(backup_db)
    text = backup_v2.export_backup()

    target = _new_database(tmp_path / "second.db")
    _use_database(target, monkeypatch)

    stats = backup_v2.import_backup(text)
    assert stats["imported"] == dict(EXPECTED_SEED_COUNTS)
    assert stats["skipped"] == {}
    assert stats["total"] == TOTAL_ROWS
    assert stats["imported_total"] == TOTAL_ROWS
    assert _snapshot_v2(target) == expected
    with target.read() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert target.scalar("SELECT COUNT(*) FROM message WHERE capture_session_id IS NULL") == 2
    # 原库（export 来源）不受导入影响。
    assert _snapshot_v2(backup_db) == expected
    assert backup_db.scalar("SELECT COUNT(*) FROM message") == 3


# ===========================================================================
# 3. skip 模式：保留已有数据 / 幂等 / 冲突 / 未知 table
# ===========================================================================

def test_skip_mode_keeps_existing_rows_and_is_idempotent(
    backup_db: TempDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_full(backup_db)
    expected = _snapshot_v2(backup_db)
    text = backup_v2.export_backup()

    target = _new_database(tmp_path / "target.db")
    _insert_rows(target, "task", [
        {"id": "TASK-BK-1", "owner_id": OWNER, "title": "本地已有任务（不覆盖）",
         "detail": "本地详情", "project": "LOCAL",
         "created_at": BASE + 1, "updated_at": BASE + 2},
    ])
    _insert_rows(target, "agent_thread", [
        {"id": "THREAD-BK-1", "owner_id": OWNER, "kind": "assistant",
         "title": "本地已有线程", "created_at": BASE + 1, "updated_at": BASE + 2},
    ])
    _use_database(target, monkeypatch)

    stats = backup_v2.import_backup(text)
    assert stats["mode"] == "skip"
    assert stats["imported"] == {**EXPECTED_SEED_COUNTS, "task": 1, "agent_thread": 1}
    assert stats["skipped"] == {"task": 1, "agent_thread": 1}
    assert stats["total"] == TOTAL_ROWS
    assert stats["imported_total"] == TOTAL_ROWS - 2
    assert stats["skipped_total"] == 2
    assert stats["removed_total"] == 0

    snap = _snapshot_v2(target)
    # 已存在的同 ID 行保持本地内容，未被备份覆盖。
    assert snap["task"]["TASK-BK-1"]["title"] == "本地已有任务（不覆盖）"
    assert snap["task"]["TASK-BK-1"]["detail"] == "本地详情"
    assert snap["task"]["TASK-BK-1"]["project"] == "LOCAL"
    assert snap["agent_thread"]["THREAD-BK-1"]["title"] == "本地已有线程"
    assert "本地已有线程" not in (snap["agent_thread"]["THREAD-BK-2"]["title"] or "")
    # 其余行与备份一致。
    for table, rows in expected.items():
        for row_id, row in rows.items():
            if (table, row_id) in {("task", "TASK-BK-1"), ("agent_thread", "THREAD-BK-1")}:
                continue
            assert snap[table][row_id] == row, (table, row_id)
    # 依赖已存在 THREAD-BK-1 的 agent_message 仍然成功导入。
    assert set(snap["agent_message"]) == {"AM-BK-1", "AM-BK-2", "AM-BK-3"}
    with target.read() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    # 重复导入：全部跳过，数据不变。
    before = _snapshot_v2(target)
    again = backup_v2.import_backup(text)
    assert again["imported"] == {}
    assert again["skipped"] == dict(EXPECTED_SEED_COUNTS)
    assert again["imported_total"] == 0
    assert again["skipped_total"] == TOTAL_ROWS
    assert again["total"] == TOTAL_ROWS
    assert again["removed_total"] == 0
    assert _snapshot_v2(target) == before


def test_duplicate_rows_and_natural_key_conflicts_are_skipped(backup_db: TempDatabase) -> None:
    task_line = _row_line("task", _task_data("TASK-DUP-1", title="重复行任务"))
    raw = _backup_text(
        task_line,
        task_line,  # 同一备份内重复
        _row_line("briefing", _briefing_data("BRF-DUP-1", date_key="2026-02-01")),
        _row_line("briefing", _briefing_data("BRF-DUP-2", date_key="2026-02-01")),  # 自然唯一键冲突
    )
    stats = backup_v2.import_backup(raw)
    assert stats["imported"] == {"task": 1, "briefing": 1}
    assert stats["skipped"] == {"task": 1, "briefing": 1}
    assert stats["total"] == 4
    assert stats["imported_total"] == 2 and stats["skipped_total"] == 2
    assert [str(r["id"]) for r in backup_db.query("SELECT id FROM task")] == ["TASK-DUP-1"]
    assert [str(r["id"]) for r in backup_db.query("SELECT id FROM briefing")] == ["BRF-DUP-1"]


def test_unknown_table_rows_are_skipped_and_counted(backup_db: TempDatabase) -> None:
    raw = _backup_text(
        _dumps_line({"type": "row", "table": "future_thing",
                     "data": {"id": "F-1", "payload": {"nested": [1, 2]}}}),
        _row_line("task", _task_data("TASK-UNK-1")),
        _dumps_line({"type": "row", "table": "future_thing", "data": {"id": "F-2"}}),
        _dumps_line({"type": "row", "table": "another_future", "data": {}}),
    )
    stats = backup_v2.import_backup(raw)
    assert stats["imported"] == {"task": 1}
    assert stats["skipped"] == {"future_thing": 2, "another_future": 1}
    assert stats["total"] == 4
    assert stats["imported_total"] == 1 and stats["skipped_total"] == 3
    assert [str(r["id"]) for r in backup_db.query("SELECT id FROM task")] == ["TASK-UNK-1"]
    with backup_db.read() as conn:
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "future_thing" not in tables and "another_future" not in tables


def test_partial_row_without_default_columns_uses_database_defaults(backup_db: TempDatabase) -> None:
    data = {
        "id": "TASK-MIN-1", "owner_id": OWNER, "title": "只有必填列",
        "created_at": BASE, "updated_at": BASE,
    }
    stats = backup_v2.import_backup(_backup_text(_row_line("task", data)))
    assert stats["imported"] == {"task": 1}
    row = dict(backup_db.query("SELECT * FROM task")[0])
    assert row["title"] == "只有必填列"
    assert row["detail"] == "" and row["kind"] == "task" and row["status"] == "todo"
    assert row["priority"] == 1 and row["due_at"] is None
    assert row["source_refs_json"] == "[]" and row["completed_at"] is None


# ===========================================================================
# 4. replace 模式：清空 v2 表后导入；事务回滚；不碰会话
# ===========================================================================

def test_replace_mode_overwrites_v2_tables_and_preserves_sessions(
    backup_db: TempDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_full(backup_db)
    expected = _snapshot_v2(backup_db)
    text = backup_v2.export_backup()

    target = _new_database(tmp_path / "replace-target.db")
    _seed_old_minimal(target)
    _use_database(target, monkeypatch)

    stats = backup_v2.import_backup(text, "replace")
    assert stats["mode"] == "replace"
    assert stats["imported"] == dict(EXPECTED_SEED_COUNTS)
    assert stats["skipped"] == {}
    assert stats["total"] == TOTAL_ROWS
    assert stats["imported_total"] == TOTAL_ROWS
    assert stats["skipped_total"] == 0
    assert stats["removed"] == {table: 1 for table in backup_v2.EXPORT_TABLES}
    assert stats["removed_total"] == 12
    assert _snapshot_v2(target) == expected

    # 旧 v2 数据全被清掉；旧会话与旧会话消息保留（会话归 v1 管）。
    assert all(
        "OLD" not in row_id
        for rows in _snapshot_v2(target).values()
        for row_id in rows
    )
    assert [str(r["id"]) for r in target.query("SELECT id FROM capture_session")] == ["CS-OLD-1"]
    all_message_ids = {str(r["id"]) for r in target.query("SELECT id FROM message")}
    assert "MSG-OLD-SESSION-1" in all_message_ids
    assert "MSG-OLD-1" not in all_message_ids
    assert all_message_ids == {"MSG-OLD-SESSION-1", "MSG-BK-INBOX-1", "MSG-BK-INBOX-2"}
    with target.read() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    # 再次 replace 同一份备份：幂等（先清后导，计数仍是全量），不产生重复行。
    again = backup_v2.import_backup(text, "replace")
    assert again["mode"] == "replace"
    assert again["imported"] == dict(EXPECTED_SEED_COUNTS)
    assert again["skipped"] == {}
    assert again["removed"] == dict(EXPECTED_SEED_COUNTS)
    assert again["removed_total"] == TOTAL_ROWS
    assert _snapshot_v2(target) == expected

    # 仅含 header 的备份 + replace：清空全部 v2 数据（含独立消息），会话数据仍保留。
    header_only = _header_line() + "\n"
    wiped = backup_v2.import_backup(header_only, "replace")
    assert wiped["imported"] == {} and wiped["skipped"] == {} and wiped["total"] == 0
    assert wiped["removed"] == dict(EXPECTED_SEED_COUNTS)
    assert wiped["removed_total"] == TOTAL_ROWS
    assert all(value == 0 for value in _counts(target).values())
    assert [str(r["id"]) for r in target.query("SELECT id FROM message")] == ["MSG-OLD-SESSION-1"]
    assert target.scalar("SELECT COUNT(*) FROM capture_session") == 1


def test_replace_mode_failure_rolls_back_deletes_and_inserts(
    backup_db: TempDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _new_database(tmp_path / "replace-rollback.db")
    _seed_old_minimal(target)
    before = _snapshot_v2(target)
    before_messages = {str(r["id"]) for r in target.query("SELECT id FROM message")}
    before_session = [dict(r) for r in target.query("SELECT * FROM capture_session")]

    bad_raw = _backup_text(
        _row_line("task", _task_data("TASK-NEW-1")),
        _row_line("agent_message", _agent_message_data("AM-BAD-1", thread_id="NO-SUCH-THREAD")),
    )
    _use_database(target, monkeypatch)
    with pytest.raises(backup_v2.BackupImportError) as excinfo:
        backup_v2.import_backup(bad_raw, "replace")
    message = str(excinfo.value)
    assert "第 3 行" in message and "agent_message" in message and "写入失败" in message

    # replace 已执行的 DELETE 与新插入的 TASK-NEW-1 全部回滚；旧数据完整回来。
    assert _snapshot_v2(target) == before
    assert {str(r["id"]) for r in target.query("SELECT id FROM message")} == before_messages
    assert [dict(r) for r in target.query("SELECT * FROM capture_session")] == before_session
    assert target.scalar("SELECT COUNT(*) FROM task WHERE id='TASK-NEW-1'") == 0


# ===========================================================================
# 5. 错误输入：400 语义（BackupImportError 带行号）、整批拒绝
# ===========================================================================

def _all_v2_empty(handle: TempDatabase) -> bool:
    return all(value == 0 for value in _counts(handle).values())


_BAD_HEADER_CASES: list[tuple[str, str, tuple[str, ...]]] = [
    ("empty", "", ("为空",)),
    ("whitespace", "\n  \n\t\n", ("为空",)),
    ("first_line_array", "[1,2,3]\n", ("第 1 行", "不是 JSON 对象")),
    ("first_line_bad_json", "{not json\n", ("第 1 行", "不是有效的 JSON")),
    ("wrong_type", _header_line(type="not-whimnote") + "\n", ("第 1 行", "首行必须是")),
    ("session_v1",
     json.dumps({"type": "session", "format": "whimnote-session", "version": 1}) + "\n",
     ("第 1 行", "会话 JSONL v1")),
    ("version_1", _header_line(version=1) + "\n", ("第 1 行", "不支持的备份版本 1")),
    ("version_str", _header_line(version="2") + "\n", ("第 1 行", "不支持的备份版本")),
    ("version_bool", _header_line(version=True) + "\n", ("第 1 行", "不支持的备份版本")),
    ("version_missing", _header_line(version=_MISSING) + "\n", ("第 1 行", "缺少 version")),
]


@pytest.mark.parametrize("raw, expected", [(case[1], case[2]) for case in _BAD_HEADER_CASES],
                         ids=[case[0] for case in _BAD_HEADER_CASES])
def test_import_rejects_empty_or_bad_header(
    backup_db: TempDatabase, raw: str, expected: tuple[str, ...]
) -> None:
    with pytest.raises(backup_v2.BackupImportError) as excinfo:
        backup_v2.import_backup(raw)
    message = str(excinfo.value)
    for part in expected:
        assert part in message, (part, message)
    assert _all_v2_empty(backup_db)


_BAD_ROW_CASES: list[tuple[str, str, tuple[str, ...]]] = [
    ("invalid_json_line2",
     _header_line() + "\n" + '{"type":"row","table":"task"\n',
     ("第 2 行不是有效的 JSON",)),
    ("non_object_row", _header_line() + "\n[1,2]\n", ("第 2 行不是 JSON 对象",)),
    ("unknown_row_type", _backup_text('{"type":"mystery","x":1}'), ("第 2 行", "未知的记录类型")),
    ("missing_type", _backup_text('{"table":"task","data":{}}'), ("第 2 行", "未知的记录类型")),
    ("duplicate_header", _header_line() + "\n" + _header_line() + "\n", ("第 2 行", "重复的备份头部")),
    ("missing_table", _backup_text('{"type":"row","data":{}}'), ("第 2 行", "table")),
    ("blank_table", _backup_text('{"type":"row","table":"  ","data":{}}'), ("第 2 行", "table")),
    ("data_is_array", _backup_text('{"type":"row","table":"task","data":[]}'),
     ("第 2 行", "data 必须是 JSON 对象")),
    ("data_missing", _backup_text('{"type":"row","table":"task"}'),
     ("第 2 行", "data 必须是 JSON 对象")),
    ("unknown_table_bad_data", _backup_text('{"type":"row","table":"future_x","data":"oops"}'),
     ("第 2 行", "data 必须是 JSON 对象")),
    ("missing_id", _backup_text(_row_line("task", _task_data("TASK-X", id=_MISSING))),
     ("第 2 行", "data.id 必须是非空字符串")),
    ("empty_id", _backup_text(_row_line("task", _task_data(""))),
     ("第 2 行", "data.id 必须是非空字符串")),
    ("numeric_id", _backup_text(_row_line("task", _task_data(123))),  # type: ignore[arg-type]
     ("第 2 行", "data.id 必须是非空字符串")),
    ("nested_column_value",
     _backup_text(_row_line("task", _task_data("TASK-NEST", source_refs_json=[{"id": "x"}]))),
     ("第 2 行", "必须是标量", "source_refs_json")),
    ("unknown_column",
     _backup_text(_row_line("task", _task_data("TASK-COL", future_column=1))),
     ("第 2 行", "不存在的列", "future_column")),
]


@pytest.mark.parametrize("raw, expected", [(case[1], case[2]) for case in _BAD_ROW_CASES],
                         ids=[case[0] for case in _BAD_ROW_CASES])
def test_import_rejects_bad_row_with_line_number(
    backup_db: TempDatabase, raw: str, expected: tuple[str, ...]
) -> None:
    with pytest.raises(backup_v2.BackupImportError) as excinfo:
        backup_v2.import_backup(raw)
    message = str(excinfo.value)
    for part in expected:
        assert part in message, (part, message)
    assert _all_v2_empty(backup_db)


_DB_ERROR_CASES: list[tuple[str, str, tuple[str, ...]]] = [
    ("fk_violation_rolls_back_prior_row",
     _backup_text(
         _row_line("task", _task_data("TASK-ROLLBACK-1")),
         _row_line("agent_message", _agent_message_data("AM-FK-1", thread_id="THREAD-NOT-EXIST")),
     ),
     ("第 3 行", "写入失败", "agent_message")),
    ("not_null_violation",
     _backup_text(_row_line("task", _task_data("TASK-NULL-1", title=_MISSING))),
     ("第 2 行", "写入失败", "NOT NULL")),
    ("check_violation",
     _backup_text(_row_line("task", _task_data("TASK-CHECK-1", kind="bogus"))),
     ("第 2 行", "写入失败", "CHECK")),
    ("unknown_column",
     _backup_text(_row_line("task", _task_data("TASK-COL-1", future_column=1))),
     ("第 2 行", "不存在的列", "future_column")),
    ("missing_owner_fk",
     _backup_text(_row_line("task", _task_data("TASK-OWNER-1", owner_id="ghost-owner"))),
     ("第 2 行", "写入失败", "FOREIGN KEY")),
]


@pytest.mark.parametrize("raw, expected", [(case[1], case[2]) for case in _DB_ERROR_CASES],
                         ids=[case[0] for case in _DB_ERROR_CASES])
def test_db_constraint_errors_report_line_and_roll_back(
    backup_db: TempDatabase, raw: str, expected: tuple[str, ...]
) -> None:
    with pytest.raises(backup_v2.BackupImportError) as excinfo:
        backup_v2.import_backup(raw)
    message = str(excinfo.value)
    for part in expected:
        assert part in message, (part, message)
    assert _all_v2_empty(backup_db)


def test_error_line_numbers_count_blank_lines(backup_db: TempDatabase) -> None:
    # 行号：1 空行、2 header、3 空行、4 合法 task、5 空行、6 非法 JSON。
    raw = "\n" + _header_line() + "\n\n" + _row_line("task", _task_data("TASK-LINE-1")) + "\n\n{bad json\n"
    with pytest.raises(backup_v2.BackupImportError) as excinfo:
        backup_v2.import_backup(raw)
    assert "第 6 行" in str(excinfo.value)
    assert _all_v2_empty(backup_db)


def test_header_only_and_bom_blank_lines_are_tolerated(backup_db: TempDatabase) -> None:
    stats = backup_v2.import_backup(_header_line() + "\n")
    assert stats["imported"] == {} and stats["skipped"] == {}
    assert stats["total"] == 0 and stats["imported_total"] == 0
    assert stats["search_index_rebuilt"] is False

    raw = "\ufeff\n" + _backup_text(_row_line("task", _task_data("TASK-BOM-1")))
    stats = backup_v2.import_backup(raw)
    assert stats["imported"] == {"task": 1}
    assert backup_db.scalar("SELECT COUNT(*) FROM task WHERE id='TASK-BOM-1'") == 1


@pytest.mark.parametrize("mode", ["merge", "overwrite", 1, ["skip"]])
def test_invalid_mode_rejected(backup_db: TempDatabase, mode: Any) -> None:
    with pytest.raises(backup_v2.BackupImportError) as excinfo:
        backup_v2.import_backup(_header_line() + "\n", mode)
    assert "mode" in str(excinfo.value)
    assert _all_v2_empty(backup_db)


def test_non_text_input_rejected(backup_db: TempDatabase) -> None:
    with pytest.raises(backup_v2.BackupImportError):
        backup_v2.import_backup(None)  # type: ignore[arg-type]
    with pytest.raises(backup_v2.BackupImportError):
        backup_v2.import_backup(123)  # type: ignore[arg-type]
    with pytest.raises(backup_v2.BackupImportError):
        backup_v2.import_backup(b"\xff\xfe\xfa")  # 非 UTF-8 bytes
    assert _all_v2_empty(backup_db)


# ===========================================================================
# 6. limits：行数上限；API 字节上限
# ===========================================================================

def test_row_limit_rejects_whole_backup(
    backup_db: TempDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_v2, "MAX_IMPORT_ROWS", 2)
    too_many = _backup_text(
        _row_line("task", _task_data("TASK-LIM-1")),
        _row_line("task", _task_data("TASK-LIM-2")),
        _row_line("task", _task_data("TASK-LIM-3")),
    )
    with pytest.raises(backup_v2.BackupTooLargeError) as excinfo:
        backup_v2.import_backup(too_many)
    assert isinstance(excinfo.value, backup_v2.BackupImportError)  # 子类，语义仍是可定位的错误
    message = str(excinfo.value)
    assert "第 4 行" in message and "上限 2 行" in message
    assert _all_v2_empty(backup_db)  # 超限在解析阶段即拒绝，不写任何行

    # 恰好等于上限可以导入。
    exactly = _backup_text(
        _row_line("task", _task_data("TASK-LIM-1")),
        _row_line("task", _task_data("TASK-LIM-2")),
    )
    stats = backup_v2.import_backup(exactly)
    assert stats["imported"] == {"task": 2}


# ===========================================================================
# 7. 导入后 memory.index.rebuild_all 钩子（成功 / 失败 / 缺失均不容忍失败）
# ===========================================================================

def _install_fake_memory_index(monkeypatch: pytest.MonkeyPatch, rebuild_all: Any) -> None:
    fake_index = types.ModuleType("app.memory.index")
    fake_index.rebuild_all = rebuild_all  # type: ignore[attr-defined]
    fake_package = types.ModuleType("app.memory")
    fake_package.__path__ = []  # type: ignore[attr-defined]
    fake_package.index = fake_index  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "app.memory", fake_package)
    monkeypatch.setitem(sys.modules, "app.memory.index", fake_index)


def test_rebuild_index_called_after_import_when_available(
    backup_db: TempDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def rebuild_all() -> int:
        calls.append(1)
        return 7

    _install_fake_memory_index(monkeypatch, rebuild_all)
    monkeypatch.setattr(backup_v2, "_try_rebuild_memory_index", _REAL_REBUILD)

    raw = _backup_text(_row_line("task", _task_data("TASK-RB-1")))
    stats = backup_v2.import_backup(raw)
    assert stats["imported"] == {"task": 1}
    assert stats["search_index_rebuilt"] is True
    assert calls == [1]

    # 成功导入后即使全部 skipped 也会再尝试一次重建（幂等、无副作用）。
    repeat = backup_v2.import_backup(raw)
    assert repeat["imported"] == {} and repeat["skipped"] == {"task": 1}
    assert repeat["search_index_rebuilt"] is True
    assert calls == [1, 1]


def test_rebuild_index_failure_is_ignored(
    backup_db: TempDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom() -> int:
        raise RuntimeError("索引重建炸了")

    _install_fake_memory_index(monkeypatch, boom)
    monkeypatch.setattr(backup_v2, "_try_rebuild_memory_index", _REAL_REBUILD)

    stats = backup_v2.import_backup(_backup_text(_row_line("task", _task_data("TASK-RB-2"))))
    assert stats["imported"] == {"task": 1}
    assert stats["search_index_rebuilt"] is False
    assert backup_db.scalar("SELECT COUNT(*) FROM task WHERE id='TASK-RB-2'") == 1


def test_missing_memory_index_is_ignored(
    backup_db: TempDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "app.memory", None)
    monkeypatch.setitem(sys.modules, "app.memory.index", None)
    monkeypatch.setattr(backup_v2, "_try_rebuild_memory_index", _REAL_REBUILD)

    stats = backup_v2.import_backup(_backup_text(_row_line("task", _task_data("TASK-RB-3"))))
    assert stats["imported"] == {"task": 1}
    assert stats["search_index_rebuilt"] is False
    assert backup_db.scalar("SELECT COUNT(*) FROM task WHERE id='TASK-RB-3'") == 1


# ===========================================================================
# 8. HTTP API：导出下载 / 导入 JSON body / 错误映射 / limits
# ===========================================================================

def test_api_export_download_headers_and_content(
    api_client: TestClient, backup_db: TempDatabase
) -> None:
    _seed_full(backup_db)
    response = api_client.get("/api/backup/export")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/x-ndjson"
    assert response.headers["content-disposition"] == 'attachment; filename="whimnote-backup-v2.jsonl"'

    header, rows = _split_export(response.text)
    assert header["type"] == "whimnote-backup" and header["version"] == 2
    assert header["app_version"] == "0.6.0"
    assert len(rows) == TOTAL_ROWS
    assert [obj["table"] for obj in rows].count("task") == 2
    assert _export_by_table(rows) == _snapshot_v2(backup_db)
    # UTF-8 中文直出；不含派生/会话表；不导出会话消息。
    assert "周三前续签合同，记得带合同附件。" in response.text
    table_names = {obj["table"] for obj in rows}
    assert "search_doc" not in table_names and "capture_session" not in table_names
    message_ids = {obj["data"]["id"] for obj in rows if obj["table"] == "message"}
    assert message_ids == {"MSG-BK-INBOX-1", "MSG-BK-INBOX-2"}
    # 响应体可按 UTF-8 正常解码（中文未损坏）。
    assert response.content.decode("utf-8") == response.text


def test_api_import_roundtrip_repeat_and_replace(
    api_client: TestClient, backup_db: TempDatabase
) -> None:
    _seed_full(backup_db)
    expected = _snapshot_v2(backup_db)
    export_response = api_client.get("/api/backup/export")
    assert export_response.status_code == 200
    text = export_response.text
    _clear_v2(backup_db)

    # 省略 mode → 默认 skip；JSON body 只含 jsonl。
    response = api_client.post("/api/backup/import", json={"jsonl": text})
    assert response.status_code == 200, response.text
    stats = response.json()
    assert stats["mode"] == "skip"
    assert stats["imported"] == dict(EXPECTED_SEED_COUNTS)
    assert stats["skipped"] == {}
    assert stats["total"] == TOTAL_ROWS
    assert stats["imported_total"] == TOTAL_ROWS and stats["skipped_total"] == 0
    assert _snapshot_v2(backup_db) == expected
    assert backup_db.scalar("SELECT COUNT(*) FROM message") == 3

    # 重复导入（带未知字段应被忽略）→ 全部 skipped。
    repeat = api_client.post(
        "/api/backup/import",
        json={"jsonl": text, "mode": "skip", "unknown_field": "ignored"},
    )
    assert repeat.status_code == 200, repeat.text
    rst = repeat.json()
    assert rst["imported"] == {}
    assert rst["skipped"] == dict(EXPECTED_SEED_COUNTS)
    assert rst["total"] == TOTAL_ROWS and rst["skipped_total"] == TOTAL_ROWS
    assert rst["imported_total"] == 0
    assert _snapshot_v2(backup_db) == expected

    # replace：先清后导；removed/imported 都是全量；会话消息仍保留。
    replaced = api_client.post("/api/backup/import", json={"jsonl": text, "mode": "replace"})
    assert replaced.status_code == 200, replaced.text
    rstat = replaced.json()
    assert rstat["mode"] == "replace"
    assert rstat["imported"] == dict(EXPECTED_SEED_COUNTS)
    assert rstat["skipped"] == {}
    assert rstat["removed"] == dict(EXPECTED_SEED_COUNTS)
    assert rstat["removed_total"] == TOTAL_ROWS
    assert _snapshot_v2(backup_db) == expected
    assert "MSG-BK-SESSION-1" in {str(r["id"]) for r in backup_db.query("SELECT id FROM message")}


def test_api_import_validation_errors(
    api_client: TestClient, backup_db: TempDatabase
) -> None:
    # JSONL 第 3 行坏 JSON → 400 且 detail 带行号；之前的合法行也不落库。
    bad_raw = _backup_text(_row_line("task", _task_data("TASK-OK-API-1")), "{broken")
    response = api_client.post("/api/backup/import", json={"jsonl": bad_raw})
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "第 3 行" in detail and "JSON" in detail
    assert _all_v2_empty(backup_db)

    # 版本错误 → 400 第 1 行。
    response = api_client.post("/api/backup/import", json={"jsonl": _header_line(version=1) + "\n"})
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "第 1 行" in detail and "version" in detail

    # 外键约束错误 → 400 第 3 行；先插入的 task 随事务回滚。
    fk_raw = _backup_text(
        _row_line("task", _task_data("TASK-OK-API-2")),
        _row_line("agent_message", _agent_message_data("AM-API-FK-1", thread_id="THREAD-NOPE")),
    )
    response = api_client.post("/api/backup/import", json={"jsonl": fk_raw})
    assert response.status_code == 400
    assert "第 3 行" in response.json()["detail"]
    assert _all_v2_empty(backup_db)

    # 未知 table → 200 跳过；返回统计正确。
    unknown_raw = _backup_text(
        _dumps_line({"type": "row", "table": "future_xyz", "data": {"id": "x"}}),
        _row_line("task", _task_data("TASK-API-UNK-1")),
    )
    response = api_client.post("/api/backup/import", json={"jsonl": unknown_raw})
    assert response.status_code == 200
    stats = response.json()
    assert stats["imported"] == {"task": 1}
    assert stats["skipped"] == {"future_xyz": 1}
    assert stats["total"] == 2

    # 非法 mode → 400。
    response = api_client.post("/api/backup/import", json={"jsonl": _header_line() + "\n", "mode": "merge"})
    assert response.status_code == 400
    assert "mode" in response.json()["detail"]

    # 缺少 jsonl / jsonl 非字符串 → 422（Pydantic 请求体校验）。
    assert api_client.post("/api/backup/import", json={"mode": "skip"}).status_code == 422
    assert api_client.post("/api/backup/import", json={"jsonl": ["not", "text"]}).status_code == 422
    assert api_client.post("/api/backup/import", json={"jsonl": None}).status_code == 422

    # 仅接受 JSON body；直接 POST 原始 JSONL 文本 → 422（文档写明）。
    raw_response = api_client.post(
        "/api/backup/import",
        content=_backup_text(_row_line("task", _task_data("TASK-API-RAW-1"))),
        headers={"content-type": "application/x-ndjson"},
    )
    assert raw_response.status_code == 422
    assert backup_db.scalar("SELECT COUNT(*) FROM task WHERE id='TASK-API-RAW-1'") == 0


def test_api_import_size_limit(
    api_client: TestClient, backup_db: TempDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = _backup_text(_row_line("task", _task_data("TASK-SIZE-1", detail="大" * 1500)))
    raw_bytes = len(raw.encode("utf-8"))
    assert raw_bytes > 1048  # 0.001MB = int(0.001*1024*1024) = 1048 字节

    monkeypatch.setattr(api_backup, "get_settings", lambda: SimpleNamespace(import_max_mb=0.001))
    response = api_client.post("/api/backup/import", json={"jsonl": raw})
    assert response.status_code == 413
    assert "上限" in response.json()["detail"]
    assert _all_v2_empty(backup_db)

    # 上限略放宽后同一请求可通过（边界检查不会误伤）。
    ok_mb = (raw_bytes + 16) / (1024 * 1024)
    monkeypatch.setattr(api_backup, "get_settings", lambda: SimpleNamespace(import_max_mb=ok_mb))
    accepted = api_client.post("/api/backup/import", json={"jsonl": raw})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["imported"] == {"task": 1}


def test_api_import_row_limit_maps_to_413(
    api_client: TestClient, backup_db: TempDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_v2, "MAX_IMPORT_ROWS", 2)
    raw = _backup_text(
        _row_line("task", _task_data("TASK-API-LIM-1")),
        _row_line("task", _task_data("TASK-API-LIM-2")),
        _row_line("task", _task_data("TASK-API-LIM-3")),
    )
    response = api_client.post("/api/backup/import", json={"jsonl": raw})
    assert response.status_code == 413
    detail = response.json()["detail"]
    assert "第 4 行" in detail and "上限" in detail
    assert _all_v2_empty(backup_db)


# ===========================================================================
# 9. 与真实 db.py 的连接集成（使用 conftest 已隔离的临时 DATABASE_PATH）
# ===========================================================================

def test_real_db_module_export_and_reimport_in_conftest_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """不经过 fixture 打桩：走 db.init_db / read_conn / write_tx 的真实连接路径。"""
    monkeypatch.setattr(backup_v2, "_try_rebuild_memory_index", lambda: False)
    db.init_db()
    task_id = "TASK-BK-" + db.next_ulid()
    title = "备份集成测试任务（临时行）"
    with db.write_tx() as conn:
        conn.execute(
            "INSERT INTO task (id, owner_id, title, detail, kind, status, priority, "
            "source_refs_json, created_at, updated_at) VALUES (?, 'local', ?, '', 'task', 'todo', 1, '[]', ?, ?)",
            (task_id, title, BASE, BASE),
        )
    try:
        text = backup_v2.export_backup()
        header, row_objects = _split_export(text)
        assert header["type"] == "whimnote-backup" and header["version"] == 2
        assert header["app_version"] == "0.6.0"
        mine = [obj for obj in row_objects if obj["table"] == "task" and obj["data"]["id"] == task_id]
        assert len(mine) == 1
        assert mine[0]["data"]["title"] == title
        assert mine[0]["data"]["owner_id"] == "local"
        assert all(obj["type"] == "row" for obj in row_objects)
        assert "search_doc" not in {obj["table"] for obj in row_objects}

        # 仅取本用例那一行 + 导出 header 做「删→导→回」；不依赖/不改动共享库中其他测试的数据。
        mini = "\n".join(_dumps_line(obj) for obj in [header, mine[0]]) + "\n"
        with db.write_tx() as conn:
            conn.execute("DELETE FROM task WHERE id = ?", (task_id,))
        stats = backup_v2.import_backup(mini)
        assert stats["imported"] == {"task": 1}
        assert stats["skipped"] == {}
        assert stats["total"] == 1
        assert stats["search_index_rebuilt"] is False
        with db.read_conn() as conn:
            rows = conn.execute("SELECT id, title, owner_id FROM task WHERE id = ?", (task_id,)).fetchall()
        assert len(rows) == 1
        assert rows[0]["title"] == title and rows[0]["owner_id"] == "local"
    finally:
        with db.write_tx() as conn:
            conn.execute("DELETE FROM task WHERE id = ?", (task_id,))

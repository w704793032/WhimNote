"""test_life*.py 共享小工具：确保测试 DB 已建、测试前后清理新建的 life 行、时间构造。

不是测试用例（无 test_ 开头函数）；由各 test_life 模块以 autouse fixture 调用。
"""
from __future__ import annotations

from typing import Any

from app.config import get_settings
from app.db import next_ulid, now, read_conn, write_tx, init_db
from app.timeutil import add_days, combine_local, day_bounds, local_date, to_epoch, week_bounds

_STATE = {"ready": False}

# 清理顺序：先投递，再提醒；其余无 FK 依赖。
LIFE_TABLES = ("reminder_delivery", "reminder", "task", "calendar_event", "briefing", "change_set")


def ensure_db() -> None:
    if not _STATE["ready"]:
        init_db()
        _STATE["ready"] = True


def snapshot_life_ids() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    with read_conn() as conn:
        for table in LIFE_TABLES:
            out[table] = {row["id"] for row in conn.execute(f"SELECT id FROM {table}")}
    return out


def cleanup_life_ids(before: dict[str, set[str]]) -> None:
    """只清理本测试期间新生且属于 life 域的行；不碰已有行与其他域数据。"""
    with write_tx() as conn:
        current = {table: {row["id"] for row in conn.execute(f"SELECT id FROM {table}")} for table in LIFE_TABLES}
        new_reminders = current["reminder"] - before.get("reminder", set())
        new_tasks = current["task"] - before.get("task", set())
        new_events = current["calendar_event"] - before.get("calendar_event", set())
        new_briefings = current["briefing"] - before.get("briefing", set())
        new_changes = current["change_set"] - before.get("change_set", set())
        if new_reminders:
            # 先删除新提醒的投递行（含邮件行）；不触碰已有 reminder 的投递记录。
            for chunk_start in range(0, len(new_reminders), 400):
                chunk = list(new_reminders)[chunk_start:chunk_start + 400]
                placeholders = ",".join("?" for _ in chunk)
                conn.execute(
                    f"DELETE FROM reminder_delivery WHERE reminder_id IN ({placeholders})", chunk
                )
            for chunk_start in range(0, len(new_reminders), 400):
                chunk = list(new_reminders)[chunk_start:chunk_start + 400]
                placeholders = ",".join("?" for _ in chunk)
                conn.execute(f"DELETE FROM reminder WHERE id IN ({placeholders})", chunk)
        for table, new_ids in (
            ("task", new_tasks),
            ("calendar_event", new_events),
            ("briefing", new_briefings),
            ("change_set", new_changes),
        ):
            for chunk_start in range(0, len(new_ids), 400):
                chunk = list(new_ids)[chunk_start:chunk_start + 400]
                placeholders = ",".join("?" for _ in chunk)
                conn.execute(f"DELETE FROM {table} WHERE id IN ({placeholders})", chunk)


def unique(prefix: str) -> str:
    return f"{prefix}-{next_ulid()[-8:]}"


def at(date_key: str, hhmm: str = "09:00") -> int:
    """本地日期+时间 → UTC epoch（按测试配置时区，不假设 UTC+8 固定差）。"""
    return combine_local(date_key, hhmm)


def today_key() -> str:
    return local_date(now())


def day_start(date_key: str | None = None) -> int:
    return day_bounds(date_key)[0]


def day_end_exclusive(date_key: str | None = None) -> int:
    return day_bounds(date_key)[1]


def ids_of(items: list[dict[str, Any]]) -> set[str]:
    return {item["id"] for item in items}


def events_since(marker: int, event_type: str | None = None) -> list[dict[str, Any]]:
    from app import events

    found = events.recent_events(after_id=marker, limit=500)
    if event_type:
        found = [e for e in found if e["type"] == event_type]
    return found


def latest_event_id() -> int:
    from app import events

    return events.latest_event_id()


def fake_settings(**updates: Any):
    """模型副本（避免改全局缓存）；常用：smtp_* 字段、timezone。"""
    return get_settings().model_copy(update=updates)

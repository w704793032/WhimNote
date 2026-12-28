"""Today 视图：纯结构化组合（无需 LLM）。brief 缺失时生成 daily 简报（确定性）。"""
from __future__ import annotations

from typing import Any

from ..config import get_settings
from ..db import now, read_conn
from ..timeutil import day_bounds, local_date
from . import calendar_service, reminders as reminders_service, tasks as tasks_service
from ._common import OWNER_ID, parse_date_key


def _sort_waiting(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        items,
        key=lambda t: (t["due_at"] is None, t["due_at"] or 0, -int(t["priority"] or 0), t["created_at"]),
    )


def collect_today(date_key: str | None = None) -> dict[str, Any]:
    """结构化收集某本地日期（缺省今天）的 Today 数据；不含 brief。"""
    settings = get_settings()
    tz = settings.timezone
    today_key = local_date(now(), tz=tz)
    date_key = parse_date_key(date_key, default=today_key)
    start, end = day_bounds(date_key, tz=tz)

    events_list = calendar_service.list_events(from_ts=start, to_ts=end)

    all_tasks = tasks_service.list_tasks("all")
    active = [t for t in all_tasks if t["status"] in ("todo", "doing")]
    tasks_due = [t for t in active if t["due_at"] is not None and start <= t["due_at"] < end]
    tasks_overdue = [t for t in active if t["due_at"] is not None and t["due_at"] < start]
    waiting = _sort_waiting([t for t in active if t["kind"] == "waiting"])
    tasks_due.sort(key=lambda t: (t["due_at"], -int(t["priority"] or 0), t["created_at"]))
    tasks_overdue.sort(key=lambda t: (t["due_at"], -int(t["priority"] or 0), t["created_at"]))

    with read_conn() as conn:
        if date_key == today_key:
            # 今天：含此前未触发的过期 scheduled 提醒（循环未跑时仍能让用户看到）
            rows = conn.execute(
                "SELECT * FROM reminder WHERE owner_id = ? AND status = 'scheduled' AND next_fire_at < ? "
                "ORDER BY next_fire_at ASC, id ASC",
                (OWNER_ID, end),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM reminder WHERE owner_id = ? AND status = 'scheduled' "
                "AND next_fire_at >= ? AND next_fire_at < ? ORDER BY next_fire_at ASC, id ASC",
                (OWNER_ID, start, end),
            ).fetchall()
    reminders_due = [reminders_service.serialize_reminder(row) for row in rows]

    from .. import changes

    pending_changes = changes.list_change_sets(status="pending", limit=100)

    return {
        "date": date_key,
        "timezone": tz,
        "events": events_list,
        "tasks_due": tasks_due,
        "tasks_overdue": tasks_overdue,
        "waiting": waiting,
        "reminders_due": reminders_due,
        "pending_changes": pending_changes,
    }


def build_today(date_key: str | None = None) -> dict[str, Any]:
    """GET /api/today：结构化 Today + daily briefing（缺失时确定性生成，不调 LLM）。"""
    data = collect_today(date_key)
    from . import briefings

    data["brief"] = briefings.get_or_generate_briefing(kind="daily", date_key=data["date"])
    return data

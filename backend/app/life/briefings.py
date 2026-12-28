"""每日简报 / 周回顾：确定性内容（可选 LLM 不在本模块范围内），幂等 (owner,kind,date_key)。"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from .. import events
from ..config import get_settings
from ..db import next_ulid, now, read_conn, write_tx
from ..timeutil import date_key_to_date, day_bounds, format_local, local_date, week_bounds
from . import tasks as tasks_service
from ._common import OWNER_ID, dumps, loads, parse_date_key

KINDS = ("daily", "weekly")
_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def serialize_briefing(row: Any) -> dict[str, Any]:
    content = loads(row["content_json"], {})
    if not isinstance(content, dict):
        content = {}
    return {
        "id": row["id"],
        "kind": row["kind"],
        "date_key": row["date_key"],
        "content": content,
        "md": row["md"] or "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _weekday_name(date_key: str) -> str:
    return _WEEKDAYS[date_key_to_date(date_key).weekday()]


def _one_line(value: Any) -> str:
    return " ".join(str(value or "").split())


def _daily_content(date_key: str) -> dict[str, Any]:
    from . import today as today_mod

    data = today_mod.collect_today(date_key)
    counts = {
        "events": len(data["events"]),
        "tasks_due": len(data["tasks_due"]),
        "tasks_overdue": len(data["tasks_overdue"]),
        "waiting": len(data["waiting"]),
        "pending_changes": len(data["pending_changes"]),
        "reminders": len(data["reminders_due"]),
    }
    return {
        "date": data["date"],
        "timezone": data["timezone"],
        "events": data["events"],
        "tasks_due": data["tasks_due"],
        "tasks_overdue": data["tasks_overdue"],
        "waiting": data["waiting"],
        "pending_changes": data["pending_changes"],
        "reminders": data["reminders_due"],
        "counts": counts,
    }


def _weekly_content(date_key: str) -> dict[str, Any]:
    settings = get_settings()
    tz = settings.timezone
    start_date, next_start_date = week_bounds(date_key, tz=tz)
    start_ts = day_bounds(start_date, tz=tz)[0]
    end_ts = day_bounds(next_start_date, tz=tz)[0]
    end_inclusive = (date_key_to_date(next_start_date) - timedelta(days=1)).isoformat()

    all_tasks = tasks_service.list_tasks("all")
    completed = [
        t for t in all_tasks
        if t["status"] == "done" and t["completed_at"] is not None
        and start_ts <= int(t["completed_at"]) < end_ts
    ]
    completed.sort(key=lambda t: (int(t["completed_at"] or 0), t["created_at"]), reverse=True)
    active = [t for t in all_tasks if t["status"] in ("todo", "doing")]
    overdue = [t for t in active if t["due_at"] is not None and t["due_at"] < end_ts]
    overdue.sort(key=lambda t: (t["due_at"], -int(t["priority"] or 0), t["created_at"]))
    upcoming = [t for t in active if t["due_at"] is not None and t["due_at"] >= end_ts]
    upcoming.sort(key=lambda t: (t["due_at"], -int(t["priority"] or 0), t["created_at"]))
    waiting = [t for t in active if t["kind"] == "waiting"]
    waiting.sort(
        key=lambda t: (t["due_at"] is None, t["due_at"] or 0, -int(t["priority"] or 0), t["created_at"])
    )
    return {
        "week_start": start_date,
        "week_end": end_inclusive,
        "timezone": tz,
        "completed": completed,
        "overdue": overdue,
        "waiting": waiting,
        "upcoming": upcoming,
        "counts": {
            "completed": len(completed),
            "overdue": len(overdue),
            "waiting": len(waiting),
            "upcoming": len(upcoming),
        },
    }


def _task_line(task: dict[str, Any], tz: str, *, show_due: bool = True) -> str:
    bits: list[str] = []
    if show_due and task.get("due_at") is not None:
        bits.append("截止 " + format_local(task["due_at"], tz=tz, fmt="%m-%d %H:%M"))
    if task.get("kind") == "promise":
        bits.append("我答应")
    elif task.get("kind") == "waiting":
        bits.append("我在等")
    counterparty = _one_line(task.get("counterparty"))
    if counterparty and task.get("kind") in ("promise", "waiting"):
        bits.append(f"对方：{counterparty}")
    if int(task.get("priority") or 0) >= 2:
        bits.append("高优先级")
    suffix = f"（{' · '.join(bits)}）" if bits else ""
    return f"- [ ] {_one_line(task.get('title'))}{suffix}"


def _md_daily(content: dict[str, Any]) -> str:
    tz = content["timezone"]
    date_key = content["date"]
    events_list = content["events"]
    tasks_due = content["tasks_due"]
    tasks_overdue = content["tasks_overdue"]
    waiting = content["waiting"]
    pending = content["pending_changes"]
    reminders = content["reminders"]
    lines: list[str] = [
        f"# 每日简报 · {date_key}（{_weekday_name(date_key)}）",
        "",
        (
            f"> 时区：{tz} · 日程 {len(events_list)} · 今日到期 {len(tasks_due)} · 逾期 {len(tasks_overdue)}"
            f" · 我在等 {len(waiting)} · 待确认 {len(pending)} · 提醒 {len(reminders)}"
        ),
        "",
        f"## 今日日程（{len(events_list)}）",
    ]
    if events_list:
        for ev in events_list:
            if ev.get("all_day"):
                line = f"- 全天 · {_one_line(ev['title'])}"
            else:
                start = format_local(ev["start_at"], tz=tz, fmt="%H:%M")
                end = format_local(ev["end_at"], tz=tz, fmt="%H:%M")
                line = f"- {start}–{end} · {_one_line(ev['title'])}"
            if ev.get("location"):
                line += f" · 地点：{_one_line(ev['location'])}"
            lines.append(line)
    else:
        lines.append("- 今天没有日程安排。")
    lines.append("")
    lines.append(f"## 今日到期（{len(tasks_due)}）")
    if tasks_due:
        lines.extend(_task_line(t, tz) for t in tasks_due)
    else:
        lines.append("- 今天没有到期的任务。")
    lines.append("")
    lines.append(f"## 已逾期（{len(tasks_overdue)}）")
    if tasks_overdue:
        lines.extend(_task_line(t, tz) for t in tasks_overdue)
    else:
        lines.append("- 没有逾期的任务。")
    lines.append("")
    lines.append(f"## 我在等（{len(waiting)}）")
    if waiting:
        lines.extend(_task_line(t, tz) for t in waiting)
    else:
        lines.append("- 没有在等别人反馈的事项。")
    lines.append("")
    lines.append(f"## 待确认（{len(pending)}）")
    if pending:
        for change in pending:
            title = _one_line(change.get("title")) or "待确认变更"
            items = change.get("items") or []
            lines.append(f"- {title}（{len(items)} 项变更）")
    else:
        lines.append("- 没有待确认的变更。")
    lines.append("")
    lines.append(f"## 今日提醒（{len(reminders)}）")
    if reminders:
        for reminder in reminders:
            when = format_local(reminder["next_fire_at"], tz=tz, fmt="%H:%M")
            if local_date(reminder["next_fire_at"], tz=tz) != date_key:
                when = format_local(reminder["next_fire_at"], tz=tz, fmt="%m-%d %H:%M")
            lines.append(f"- {when} · {_one_line(reminder['text'])}")
    else:
        lines.append("- 今天没有待触发的提醒。")
    lines.append("")
    lines.append("---")
    lines.append("本简报由 WhimNote 按结构化数据确定性生成，未调用模型。")
    return "\n".join(lines)


def _md_weekly(content: dict[str, Any]) -> str:
    tz = content["timezone"]
    lines: list[str] = [
        f"# 周回顾 · {content['week_start']} ~ {content['week_end']}",
        "",
        (
            f"> 时区：{tz} · 本周完成 {len(content['completed'])} · 未完成/逾期 {len(content['overdue'])}"
            f" · 我在等 {len(content['waiting'])} · 下周及以后 {len(content['upcoming'])}"
        ),
        "",
        f"## 本周完成（{len(content['completed'])}）",
    ]
    if content["completed"]:
        for task in content["completed"]:
            when = format_local(task["completed_at"], tz=tz, fmt="%m-%d %H:%M")
            lines.append(f"- [x] {_one_line(task['title'])}（完成于 {when}）")
    else:
        lines.append("- 本周还没有完成的任务。")
    lines.append("")
    lines.append(f"## 未完成 / 逾期（{len(content['overdue'])}）")
    if content["overdue"]:
        lines.extend(_task_line(t, tz) for t in content["overdue"])
    else:
        lines.append("- 没有逾期或本周到期未完成的任务。")
    lines.append("")
    lines.append(f"## 我在等（{len(content['waiting'])}）")
    if content["waiting"]:
        lines.extend(_task_line(t, tz) for t in content["waiting"])
    else:
        lines.append("- 没有在等别人反馈的事项。")
    lines.append("")
    lines.append(f"## 下周及以后（{len(content['upcoming'])}）")
    if content["upcoming"]:
        lines.extend(_task_line(t, tz) for t in content["upcoming"])
    else:
        lines.append("- 下周及以后没有已排期的任务。")
    lines.append("")
    lines.append("---")
    lines.append("本周回顾由 WhimNote 按结构化数据确定性生成，未调用模型。")
    return "\n".join(lines)


def list_briefings(kind: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
    normalized: str | None = None
    if kind is not None:
        raw = str(kind).strip().lower()
        if raw not in ("", "all"):
            if raw not in KINDS:
                raise ValueError(f"kind 不支持：{kind}（可选：daily/weekly）")
            normalized = raw
    limit = max(1, min(int(limit or 30), 200))
    clauses = ["owner_id = ?"]
    params: list[Any] = [OWNER_ID]
    if normalized:
        clauses.append("kind = ?")
        params.append(normalized)
    sql = (
        f"SELECT * FROM briefing WHERE {' AND '.join(clauses)} "
        "ORDER BY date_key DESC, created_at DESC, id DESC LIMIT ?"
    )
    with read_conn() as conn:
        rows = conn.execute(sql, (*params, limit)).fetchall()
    return [serialize_briefing(row) for row in rows]


def get_or_generate_briefing(kind: str = "daily", date_key: str | None = None, force: bool = False) -> dict[str, Any]:
    """幂等读取或（force/缺失时）生成简报；daily/weekly 均为确定性内容。"""
    normalized = str(kind or "daily").strip().lower() or "daily"
    if normalized not in KINDS:
        raise ValueError(f"kind 不支持：{kind}（可选：daily/weekly）")
    tz = get_settings().timezone
    date_key = parse_date_key(date_key, default=local_date(now(), tz=tz))

    with read_conn() as conn:
        row = conn.execute(
            "SELECT * FROM briefing WHERE owner_id = ? AND kind = ? AND date_key = ?",
            (OWNER_ID, normalized, date_key),
        ).fetchone()
    if row is not None and not force:
        return serialize_briefing(row)

    if normalized == "daily":
        content = _daily_content(date_key)
        md = _md_daily(content)
    else:
        content = _weekly_content(date_key)
        md = _md_weekly(content)

    ts = now()
    content_json = dumps(content)
    with write_tx() as conn:
        existing = conn.execute(
            "SELECT id, created_at FROM briefing WHERE owner_id = ? AND kind = ? AND date_key = ?",
            (OWNER_ID, normalized, date_key),
        ).fetchone()
        if existing is not None:
            briefing_id = existing["id"]
            conn.execute(
                "UPDATE briefing SET content_json = ?, md = ?, updated_at = ? WHERE id = ?",
                (content_json, md, ts, briefing_id),
            )
        else:
            briefing_id = next_ulid()
            conn.execute(
                "INSERT INTO briefing (id, owner_id, kind, date_key, content_json, md, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (briefing_id, OWNER_ID, normalized, date_key, content_json, md, ts, ts),
            )

    with read_conn() as conn:
        saved = conn.execute("SELECT * FROM briefing WHERE id = ?", (briefing_id,)).fetchone()
    if saved is None:
        raise ValueError("简报生成失败")
    briefing = serialize_briefing(saved)
    events.publish(
        "briefing_ready",
        data={
            "id": briefing_id,
            "briefing_id": briefing_id,
            "kind": normalized,
            "date_key": date_key,
            "briefing": briefing,
        },
    )
    return briefing


async def handle_briefing_job(payload: dict[str, Any] | None) -> dict[str, Any]:
    """jobs dispatch 入口：payload {kind?, date_key?/date?, force?}；返回 briefing dict。"""
    payload = payload or {}
    kind = payload.get("kind") or "daily"
    date_key = payload.get("date_key") or payload.get("date")
    force = bool(payload.get("force"))
    return get_or_generate_briefing(kind=kind, date_key=date_key, force=force)

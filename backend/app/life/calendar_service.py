"""本地日程：CRUD、重叠冲突检测与 ICS 导出（不做外部日历同步）。"""
from __future__ import annotations

from typing import Any

from .. import events
from ..config import get_settings
from ..db import next_ulid, now, read_conn, write_tx
from ..timeutil import to_epoch
from ._common import (
    OWNER_ID,
    clean_int,
    clean_text,
    clean_timezone,
    clean_title,
    dumps,
    loads,
    refs,
    to_bool,
    window_end,
    window_start,
)
from .ics import build_ics


def serialize_event(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "start_at": int(row["start_at"]),
        "end_at": int(row["end_at"]),
        "all_day": bool(row["all_day"]),
        "timezone": row["timezone"],
        "location": row["location"] or "",
        "notes": row["notes"] or "",
        "source_refs": loads(row["source_refs_json"], []),
        "trip_id": row["trip_id"],
        "trip_version": row["trip_version"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _required_time(value: Any, field: str, tz: str | None = None) -> int:
    if value is None or value == "":
        raise ValueError(f"{field} 不能为空")
    try:
        return int(to_epoch(value, tz=tz))
    except ValueError as exc:
        raise ValueError(f"{field} 无法解析：{value}") from exc


def _optional_id(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_version(value: Any) -> int | None:
    if value is None or value == "":
        return None
    return clean_int(value, "trip_version", minimum=0)


def _check_range(start_at: int, end_at: int) -> None:
    if end_at < start_at:
        raise ValueError("结束时间不能早于开始时间（end_at >= start_at）")


def get_event(event_id: str) -> dict[str, Any] | None:
    with read_conn() as conn:
        row = conn.execute("SELECT * FROM calendar_event WHERE id = ?", (event_id,)).fetchone()
    return serialize_event(row) if row is not None else None


def list_events(from_ts: Any = None, to_ts: Any = None) -> list[dict[str, Any]]:
    """重叠区间查询：end_at > from 且 start_at < to；无参数返回全部。date-only 按当地日界处理。"""
    tz = get_settings().timezone
    start = window_start(from_ts, tz=tz)
    end = window_end(to_ts, tz=tz)
    if start is not None and end is not None and start >= end:
        return []
    clauses = ["owner_id = ?"]
    params: list[Any] = [OWNER_ID]
    if start is not None:
        clauses.append("end_at > ?")
        params.append(start)
    if end is not None:
        clauses.append("start_at < ?")
        params.append(end)
    sql = f"SELECT * FROM calendar_event WHERE {' AND '.join(clauses)} ORDER BY start_at ASC, end_at ASC, id ASC"
    with read_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [serialize_event(row) for row in rows]


def create_event(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("日程数据必须是对象")
    settings = get_settings()
    tz = clean_timezone(data.get("timezone"), settings.timezone)
    title = clean_title(data.get("title"), "日程标题")
    start_at = _required_time(data.get("start_at"), "start_at", tz)
    raw_end = data.get("end_at")
    end_at = start_at + 3600 if raw_end is None or raw_end == "" else _required_time(raw_end, "end_at", tz)
    _check_range(start_at, end_at)
    all_day_raw = data.get("all_day")
    all_day = False if all_day_raw is None else to_bool(all_day_raw)
    location = clean_text(data.get("location"), "").strip()
    notes = clean_text(data.get("notes"), "").strip()
    source_refs = refs(data.get("source_refs"))
    trip_id = _optional_id(data.get("trip_id"))
    trip_version = _optional_version(data.get("trip_version"))

    event_id = next_ulid()
    ts = now()
    with write_tx() as conn:
        conn.execute(
            "INSERT INTO calendar_event (id, owner_id, title, start_at, end_at, all_day, timezone, location, notes, "
            "source_refs_json, trip_id, trip_version, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event_id, OWNER_ID, title, start_at, end_at, 1 if all_day else 0, tz,
                location, notes, dumps(source_refs), trip_id, trip_version, ts, ts,
            ),
        )
    event = get_event(event_id)
    assert event is not None
    events.publish("event_changed", data={"id": event_id, "action": "created", "event": event})
    return event


def update_event(event_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise ValueError("更新数据必须是对象")
    settings = get_settings()
    ts = now()
    with write_tx() as conn:
        row = conn.execute("SELECT * FROM calendar_event WHERE id = ?", (event_id,)).fetchone()
        if row is None:
            raise ValueError("日程不存在")
        values: dict[str, Any] = {
            "title": row["title"],
            "start_at": int(row["start_at"]),
            "end_at": int(row["end_at"]),
            "all_day": int(row["all_day"] or 0),
            "timezone": row["timezone"],
            "location": row["location"] or "",
            "notes": row["notes"] or "",
            "source_refs_json": row["source_refs_json"],
            "trip_id": row["trip_id"],
            "trip_version": row["trip_version"],
        }
        if "timezone" in patch:
            values["timezone"] = clean_timezone(patch["timezone"], settings.timezone)
        tz = values["timezone"]
        if "title" in patch:
            values["title"] = clean_title(patch["title"], "日程标题")
        if "start_at" in patch:
            values["start_at"] = _required_time(patch["start_at"], "start_at", tz)
        if "end_at" in patch:
            values["end_at"] = _required_time(patch["end_at"], "end_at", tz)
        if "all_day" in patch:
            values["all_day"] = 1 if to_bool(patch["all_day"]) else 0
        if "location" in patch:
            values["location"] = clean_text(patch["location"], "").strip()
        if "notes" in patch:
            values["notes"] = clean_text(patch["notes"], "").strip()
        if "source_refs" in patch:
            values["source_refs_json"] = dumps(refs(patch["source_refs"]))
        if "trip_id" in patch:
            values["trip_id"] = _optional_id(patch["trip_id"])
        if "trip_version" in patch:
            values["trip_version"] = _optional_version(patch["trip_version"])
        _check_range(values["start_at"], values["end_at"])
        conn.execute(
            "UPDATE calendar_event SET title=?, start_at=?, end_at=?, all_day=?, timezone=?, location=?, notes=?, "
            "source_refs_json=?, trip_id=?, trip_version=?, updated_at=? WHERE id=?",
            (
                values["title"], values["start_at"], values["end_at"], values["all_day"],
                values["timezone"], values["location"], values["notes"], values["source_refs_json"],
                values["trip_id"], values["trip_version"], ts, event_id,
            ),
        )
    event = get_event(event_id)
    assert event is not None
    events.publish("event_changed", data={"id": event_id, "action": "updated", "event": event})
    return event


def delete_event(event_id: str) -> dict[str, Any]:
    """物理删除，返回删除前快照。"""
    with write_tx() as conn:
        row = conn.execute("SELECT * FROM calendar_event WHERE id = ?", (event_id,)).fetchone()
        if row is None:
            raise ValueError("日程不存在")
        snapshot = serialize_event(row)
        conn.execute("DELETE FROM calendar_event WHERE id = ?", (event_id,))
    events.publish("event_changed", data={"id": event_id, "action": "deleted", "event": snapshot})
    return snapshot


def find_conflicts(start_at: Any, end_at: Any, exclude_id: str | None = None) -> list[dict[str, Any]]:
    """与新时间区间重叠的既有事件：existing.start < end 且 existing.end > start。"""
    tz = get_settings().timezone
    start = _required_time(start_at, "start_at", tz)
    end = _required_time(end_at, "end_at", tz)
    _check_range(start, end)
    clauses = ["owner_id = ?", "start_at < ?", "end_at > ?"]
    params: list[Any] = [OWNER_ID, end, start]
    if exclude_id:
        clauses.append("id != ?")
        params.append(exclude_id)
    sql = (
        f"SELECT * FROM calendar_event WHERE {' AND '.join(clauses)} "
        "ORDER BY start_at ASC, end_at ASC, id ASC"
    )
    with read_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [serialize_event(row) for row in rows]


def export_ics(from_ts: Any = None, to_ts: Any = None) -> str:
    """RFC5545（UTC Z）ICS 文本；UID=<event id>@whimnote。"""
    return build_ics(list_events(from_ts, to_ts))

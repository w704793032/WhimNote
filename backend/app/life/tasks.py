"""任务 / 承诺 / 等待：CRUD、视图筛选、完成/取消与关联提醒联动。"""
from __future__ import annotations

from typing import Any

from .. import events
from ..config import get_settings
from ..db import next_ulid, now, read_conn, write_tx
from ..timeutil import day_bounds, local_date, to_epoch
from ._common import (
    OWNER_ID,
    clean_choice,
    clean_priority,
    clean_text,
    clean_title,
    date_bound,
    dumps,
    loads,
    refs,
)

KINDS = ("task", "promise", "waiting")
STATUSES = ("todo", "doing", "done", "cancelled")
VIEWS = ("all", "today", "upcoming", "promise", "waiting", "done")


def serialize_task(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "detail": row["detail"] or "",
        "kind": row["kind"],
        "status": row["status"],
        "priority": int(row["priority"] or 0),
        "due_at": row["due_at"],
        "counterparty": row["counterparty"] or "",
        "project": row["project"] or "",
        "source_refs": loads(row["source_refs_json"], []),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "completed_at": row["completed_at"],
    }


def _coerce_due(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(to_epoch(value))
    except ValueError as exc:
        raise ValueError(f"due_at 无法解析：{value}") from exc


def _publish(task: dict[str, Any], action: str) -> None:
    events.publish("task_changed", data={"id": task["id"], "action": action, "task": task})


def _linked_scheduled_reminders(conn: Any, task_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT id FROM reminder WHERE task_id = ? AND status = 'scheduled'", (task_id,)
    ).fetchall()
    return [row["id"] for row in rows]


def _publish_reminders_done(reminder_ids: list[str]) -> None:
    if not reminder_ids:
        return
    from . import reminders as reminders_service

    for reminder_id in reminder_ids:
        reminder = reminders_service.get_reminder(reminder_id)
        if reminder is not None:
            events.publish(
                "reminder_changed",
                data={"id": reminder_id, "action": "completed", "reminder": reminder},
            )


def get_task(task_id: str) -> dict[str, Any] | None:
    with read_conn() as conn:
        row = conn.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone()
    return serialize_task(row) if row is not None else None


def list_tasks(
    view: str = "all",
    date_from: Any = None,
    date_to: Any = None,
) -> list[dict[str, Any]]:
    """view: all|today|upcoming|promise|waiting|done。

    - all: 非 cancelled（todo/doing/done）
    - today: todo/doing 且 due_at 落在本地日区间（默认今天；可用 date_from/date_to 覆盖）
    - upcoming: todo/doing 且 due_at >= 当前时刻
    - promise: todo/doing 且 kind=promise；waiting: todo/doing 且 kind=waiting
    - done: status=done
    date_from / date_to 可为 epoch/ISO/YYYY-MM-DD（date-only 的 date_to 含当天），按 due_at 过滤。
    """
    normalized = str(view or "all").strip().lower() or "all"
    if normalized not in VIEWS:
        raise ValueError(f"view 不支持：{view}（可选：{'/'.join(VIEWS)}）")
    tz = get_settings().timezone
    from_ts = date_bound(date_from, end=False, tz=tz)
    to_ts = date_bound(date_to, end=True, tz=tz)

    clauses: list[str] = ["owner_id = ?"]
    params: list[Any] = [OWNER_ID]

    if normalized == "all":
        clauses.append("status != 'cancelled'")
    elif normalized == "today":
        if from_ts is None and to_ts is None:
            start, end = day_bounds(local_date(now(), tz=tz), tz=tz)
            from_ts, to_ts = start, end - 1
        clauses.append("status IN ('todo', 'doing')")
        clauses.append("due_at IS NOT NULL")
        if from_ts is not None:
            clauses.append("due_at >= ?")
            params.append(from_ts)
        if to_ts is not None:
            clauses.append("due_at <= ?")
            params.append(to_ts)
    elif normalized == "upcoming":
        clauses.append("status IN ('todo', 'doing')")
        clauses.append("due_at IS NOT NULL")
        clauses.append("due_at >= ?")
        params.append(now())
    elif normalized == "promise":
        clauses.append("kind = 'promise'")
        clauses.append("status IN ('todo', 'doing')")
    elif normalized == "waiting":
        clauses.append("kind = 'waiting'")
        clauses.append("status IN ('todo', 'doing')")
    elif normalized == "done":
        clauses.append("status = 'done'")

    if normalized != "today":
        if from_ts is not None:
            clauses.append("due_at IS NOT NULL")
            clauses.append("due_at >= ?")
            params.append(from_ts)
        if to_ts is not None:
            clauses.append("due_at IS NOT NULL")
            clauses.append("due_at <= ?")
            params.append(to_ts)

    if normalized == "done":
        order = (
            "CASE WHEN completed_at IS NULL THEN 1 ELSE 0 END, "
            "completed_at DESC, updated_at DESC, id DESC"
        )
    else:
        order = (
            "CASE status WHEN 'todo' THEN 0 WHEN 'doing' THEN 1 ELSE 2 END, "
            "CASE WHEN due_at IS NULL THEN 1 ELSE 0 END, due_at ASC, "
            "priority DESC, created_at DESC, id DESC"
        )

    sql = f"SELECT * FROM task WHERE {' AND '.join(clauses)} ORDER BY {order}"
    with read_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [serialize_task(row) for row in rows]


def create_task(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("任务数据必须是对象")
    title = clean_title(data.get("title"), "任务标题")
    detail = clean_text(data.get("detail"), "").strip()
    kind = clean_choice(data.get("kind"), KINDS, "kind", default="task")
    status = clean_choice(data.get("status"), STATUSES, "status", default="todo")
    raw_priority = data.get("priority")
    priority = 1 if raw_priority is None else clean_priority(raw_priority)
    due_at = _coerce_due(data.get("due_at"))
    counterparty = clean_text(data.get("counterparty"), "").strip()
    project = clean_text(data.get("project"), "").strip()
    source_refs = refs(data.get("source_refs"))

    task_id = next_ulid()
    ts = now()
    completed_at = ts if status == "done" else None
    with write_tx() as conn:
        conn.execute(
            "INSERT INTO task (id, owner_id, title, detail, kind, status, priority, due_at, "
            "counterparty, project, source_refs_json, created_at, updated_at, completed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                task_id, OWNER_ID, title, detail, kind, status, priority, due_at,
                counterparty, project, dumps(source_refs), ts, ts, completed_at,
            ),
        )
    task = get_task(task_id)
    assert task is not None
    _publish(task, "created")
    return task


def update_task(task_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise ValueError("更新数据必须是对象")
    ts = now()
    closed_reminder_ids: list[str] = []
    old_status = ""
    new_status = ""
    with write_tx() as conn:
        row = conn.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise ValueError("任务不存在")
        old_status = row["status"]
        values: dict[str, Any] = {
            "title": row["title"],
            "detail": row["detail"] or "",
            "kind": row["kind"],
            "status": row["status"],
            "priority": int(row["priority"] or 0),
            "due_at": row["due_at"],
            "counterparty": row["counterparty"] or "",
            "project": row["project"] or "",
            "source_refs_json": row["source_refs_json"],
            "completed_at": row["completed_at"],
        }
        if "title" in patch:
            values["title"] = clean_title(patch["title"], "任务标题")
        if "detail" in patch:
            values["detail"] = clean_text(patch["detail"], "").strip()
        if "kind" in patch:
            values["kind"] = clean_choice(patch["kind"], KINDS, "kind")
        if "status" in patch:
            values["status"] = clean_choice(patch["status"], STATUSES, "status")
        if "priority" in patch:
            values["priority"] = clean_priority(patch["priority"])
        if "due_at" in patch:
            values["due_at"] = _coerce_due(patch["due_at"])
        if "counterparty" in patch:
            values["counterparty"] = clean_text(patch["counterparty"], "").strip()
        if "project" in patch:
            values["project"] = clean_text(patch["project"], "").strip()
        if "source_refs" in patch:
            values["source_refs_json"] = dumps(refs(patch["source_refs"]))

        new_status = values["status"]
        if new_status == "done":
            if old_status != "done" or row["completed_at"] is None:
                values["completed_at"] = ts
        else:
            values["completed_at"] = None

        conn.execute(
            "UPDATE task SET title=?, detail=?, kind=?, status=?, priority=?, due_at=?, "
            "counterparty=?, project=?, source_refs_json=?, updated_at=?, completed_at=? WHERE id=?",
            (
                values["title"], values["detail"], values["kind"], values["status"],
                values["priority"], values["due_at"], values["counterparty"], values["project"],
                values["source_refs_json"], ts, values["completed_at"], task_id,
            ),
        )
        if new_status in ("done", "cancelled") and old_status != new_status:
            closed_reminder_ids = _linked_scheduled_reminders(conn, task_id)
            if closed_reminder_ids:
                conn.execute(
                    "UPDATE reminder SET status = 'done', updated_at = ? "
                    "WHERE task_id = ? AND status = 'scheduled'",
                    (ts, task_id),
                )
    task = get_task(task_id)
    assert task is not None
    _publish_reminders_done(closed_reminder_ids)
    action = "completed" if new_status == "done" and old_status != "done" else "updated"
    _publish(task, action)
    return task


def delete_task(task_id: str) -> dict[str, Any]:
    """软删：status=cancelled；同时关闭关联的 scheduled 提醒。"""
    ts = now()
    closed_reminder_ids: list[str] = []
    already_cancelled = False
    with write_tx() as conn:
        row = conn.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise ValueError("任务不存在")
        if row["status"] == "cancelled":
            already_cancelled = True
        else:
            closed_reminder_ids = _linked_scheduled_reminders(conn, task_id)
            conn.execute(
                "UPDATE task SET status = 'cancelled', completed_at = NULL, updated_at = ? WHERE id = ?",
                (ts, task_id),
            )
            if closed_reminder_ids:
                conn.execute(
                    "UPDATE reminder SET status = 'done', updated_at = ? "
                    "WHERE task_id = ? AND status = 'scheduled'",
                    (ts, task_id),
                )
    task = get_task(task_id)
    assert task is not None
    if already_cancelled:
        return task
    _publish_reminders_done(closed_reminder_ids)
    _publish(task, "deleted")
    return task

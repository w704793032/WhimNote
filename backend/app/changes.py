"""v0.6 统一变更集：收件箱建议 / 助理写入 / 确认 / 拒绝 / 撤销 / 审计（唯一入口）。"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from . import events
from .db import next_ulid, now, read_conn, write_tx

OBJECT_TYPES = ("task", "reminder", "calendar_event", "memory_item")
ACTIONS = ("create", "update", "delete")


def _loads(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (list, dict)):
        return value
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def serialize_change(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "origin": row["origin"],
        "status": row["status"],
        "title": row["title"] or "",
        "summary_md": row["summary_md"] or "",
        "items": _loads(row["items_json"], []),
        "source_refs": _loads(row["source_refs_json"], []),
        "thread_id": row["thread_id"],
        "message_id": row["message_id"],
        "created_at": row["created_at"],
        "resolved_at": row["resolved_at"],
    }


def _fetch(change_id: str) -> Any:
    with read_conn() as conn:
        return conn.execute("SELECT * FROM change_set WHERE id = ?", (change_id,)).fetchone()


def get_change_set(change_id: str) -> dict[str, Any] | None:
    row = _fetch(change_id)
    return serialize_change(row) if row is not None else None


def list_change_sets(*, status: str | None = None, origin: str | None = None,
                     limit: int = 100, message_id: str | None = None) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit or 100), 500))
    clauses: list[str] = ["owner_id = ?"]
    params: list[Any] = ["local"]
    if status:
        clauses.append("status = ?"); params.append(status)
    if origin:
        clauses.append("origin = ?"); params.append(origin)
    if message_id:
        clauses.append("message_id = ?"); params.append(message_id)
    sql = f"SELECT * FROM change_set WHERE {' AND '.join(clauses)} ORDER BY created_at DESC, id DESC LIMIT ?"
    with read_conn() as conn:
        rows = conn.execute(sql, (*params, limit)).fetchall()
    return [serialize_change(r) for r in rows]


def _service(obj_type: str) -> Any:
    """延迟导入，避免模块循环依赖；service 必须实现契约中的 CRUD 函数。"""
    if obj_type == "task":
        from .life import tasks as mod
    elif obj_type == "reminder":
        from .life import reminders as mod
    elif obj_type == "calendar_event":
        from .life import calendar_service as mod
    elif obj_type == "memory_item":
        from .memory import memories as mod
    else:
        raise ValueError(f"不支持的 object_type: {obj_type}")
    return mod


def _fn(mod: Any, name: str) -> Any:
    fn = getattr(mod, name, None)
    if fn is None:
        raise ValueError(f"service 缺少函数 {mod.__name__}.{name}")
    return fn


def _get_live(obj_type: str, object_id: str) -> dict[str, Any] | None:
    mod = _service(obj_type)
    getter = "get_task" if obj_type == "task" else "get_reminder" if obj_type == "reminder" else "get_event" if obj_type == "calendar_event" else "get_memory"
    return _fn(mod, getter)(object_id)


def _create_live(obj_type: str, data: dict[str, Any]) -> dict[str, Any]:
    mod = _service(obj_type)
    return _fn(mod, "create_" + {"task": "task", "reminder": "reminder", "calendar_event": "event", "memory_item": "memory"}[obj_type])(data)


def _update_live(obj_type: str, object_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    mod = _service(obj_type)
    return _fn(mod, "update_" + {"task": "task", "reminder": "reminder", "calendar_event": "event", "memory_item": "memory"}[obj_type])(object_id, patch)


def _delete_live(obj_type: str, object_id: str) -> dict[str, Any]:
    mod = _service(obj_type)
    return _fn(mod, "delete_" + {"task": "task", "reminder": "reminder", "calendar_event": "event", "memory_item": "memory"}[obj_type])(object_id)


READ_ONLY_KEYS = {"id", "created_at", "updated_at", "completed_at"}


def _snapshot(obj: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in obj.items() if k not in READ_ONLY_KEYS}


def _normalize_items(items: list[dict[str, Any]], *, apply_now: bool, fallback_refs: list[Any] | None = None) -> list[dict[str, Any]]:
    if not isinstance(items, list) or not items:
        raise ValueError("change_set 需要至少一个变更项")
    out: list[dict[str, Any]] = []
    for raw in items:
        if not isinstance(raw, dict):
            raise ValueError("变更项必须是对象")
        action = str(raw.get("action") or "create")
        ot = str(raw.get("object_type") or "")
        if action not in ACTIONS:
            raise ValueError(f"不支持的 action: {action}")
        if ot not in OBJECT_TYPES:
            raise ValueError(f"不支持的 object_type: {ot}")
        item: dict[str, Any] = {"action": action, "object_type": ot}
        if action == "create":
            after = raw.get("after")
            if not isinstance(after, dict) or not after:
                raise ValueError("create 变更项缺少 after")
            item["after"] = dict(after)
            if fallback_refs and "source_refs" not in item["after"]:
                item["after"]["source_refs"] = fallback_refs
        else:
            object_id = raw.get("object_id")
            if not object_id:
                raise ValueError(f"{action} 变更项缺少 object_id")
            live = _get_live(ot, str(object_id))
            if live is None:
                raise ValueError(f"对象不存在: {ot}/{object_id}")
            item["object_id"] = str(object_id)
            before = raw.get("before") if isinstance(raw.get("before"), dict) else None
            item["before"] = _snapshot(live) if before is None else before
            if action == "update":
                after = raw.get("after")
                if not isinstance(after, dict) or not after:
                    raise ValueError("update 变更项缺少 after")
                item["after"] = dict(after)
            else:
                item["after"] = None
        out.append(item)
    return out


def _apply_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    applied: list[dict[str, Any]] = []
    for item in items:
        ot = item["object_type"]
        action = item["action"]
        if action == "create":
            created = _create_live(ot, dict(item.get("after") or {}))
            new_item = {"action": "create", "object_type": ot, "object_id": created["id"], "before": None, "after": created}
            applied.append(new_item)
        elif action == "update":
            prev = item.get("before") or _snapshot(_get_live(ot, item["object_id"]) or {})
            updated = _update_live(ot, item["object_id"], dict(item.get("after") or {}))
            applied.append({"action": "update", "object_type": ot, "object_id": item["object_id"], "before": prev, "after": updated})
        else:
            before = item.get("before") or _snapshot(_get_live(ot, item["object_id"]) or {})
            _delete_live(ot, item["object_id"])
            applied.append({"action": "delete", "object_type": ot, "object_id": item["object_id"], "before": before, "after": None})
    return applied


def create_change_set(*, origin: str = "assistant", items: list[dict[str, Any]], title: str = "",
                      summary_md: str = "", source_refs: list[Any] | None = None,
                      thread_id: str | None = None, message_id: str | None = None,
                      idempotency_key: str | None = None, apply_now: bool = False) -> dict[str, Any]:
    if origin not in ("inbox", "assistant", "user", "job", "system"):
        raise ValueError(f"不支持的 origin: {origin}")
    if idempotency_key:
        with read_conn() as conn:
            existing = conn.execute("SELECT * FROM change_set WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
        if existing is not None:
            return serialize_change(existing)
    normalized = _normalize_items(items, apply_now=apply_now, fallback_refs=source_refs)
    change_id = next_ulid()
    ts = now()
    if apply_now:
        applied_items = _apply_items(normalized)
        status = "applied"
        items_json = _dumps(applied_items)
        resolved_at: int | None = ts
    else:
        status = "pending"
        items_json = _dumps(normalized)
        resolved_at = None
    try:
        with write_tx() as conn:
            conn.execute(
                "INSERT INTO change_set (id, owner_id, origin, status, title, summary_md, items_json, source_refs_json, "
                "thread_id, message_id, idempotency_key, created_at, resolved_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (change_id, "local", origin, status, title or "", summary_md or "", items_json,
                 _dumps(source_refs or []), thread_id, message_id, idempotency_key, ts, resolved_at),
            )
    except sqlite3.IntegrityError:
        if idempotency_key:
            with read_conn() as conn:
                existing = conn.execute("SELECT * FROM change_set WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
            if existing is not None:
                return serialize_change(existing)
        raise
    row = _fetch(change_id)
    result = serialize_change(row)
    events.publish("change_set_created", data={"id": change_id, "status": status, "origin": origin, "thread_id": thread_id, "message_id": message_id})
    if apply_now:
        events.publish("change_set_resolved", data={"id": change_id, "status": status, "origin": origin})
    return result


def confirm_change_set(change_id: str) -> dict[str, Any]:
    row = _fetch(change_id)
    if row is None:
        raise ValueError("变更集不存在")
    if row["status"] != "pending":
        raise ValueError(f"变更集当前状态为 {row['status']}，不能确认")
    items = _loads(row["items_json"], [])
    applied_items = _apply_items(items)
    ts = now()
    with write_tx() as conn:
        cur = conn.execute(
            "UPDATE change_set SET status = 'applied', items_json = ?, resolved_at = ? WHERE id = ? AND status = 'pending'",
            (_dumps(applied_items), ts, change_id),
        )
        if cur.rowcount == 0:
            raise ValueError("变更集已被处理，请刷新")
    events.publish("change_set_resolved", data={"id": change_id, "status": "applied", "origin": row["origin"], "message_id": row["message_id"]})
    return get_change_set(change_id) or {}


def reject_change_set(change_id: str) -> dict[str, Any]:
    row = _fetch(change_id)
    if row is None:
        raise ValueError("变更集不存在")
    if row["status"] != "pending":
        raise ValueError(f"变更集当前状态为 {row['status']}，不能拒绝")
    ts = now()
    with write_tx() as conn:
        cur = conn.execute("UPDATE change_set SET status = 'rejected', resolved_at = ? WHERE id = ? AND status = 'pending'", (ts, change_id))
        if cur.rowcount == 0:
            raise ValueError("变更集已被处理，请刷新")
    events.publish("change_set_resolved", data={"id": change_id, "status": "rejected", "origin": row["origin"], "message_id": row["message_id"]})
    return get_change_set(change_id) or {}


def undo_change_set(change_id: str) -> dict[str, Any]:
    row = _fetch(change_id)
    if row is None:
        raise ValueError("变更集不存在")
    if row["status"] == "undone":
        raise ValueError("该变更集已经撤销")
    if row["status"] != "applied":
        raise ValueError(f"只有已应用的变更集可以撤销（当前 {row['status']}）")
    items = _loads(row["items_json"], [])
    new_items: list[dict[str, Any]] = []
    for item in reversed(items):
        ot = item["object_type"]
        action = item["action"]
        if action == "create":
            try:
                _delete_live(ot, item["object_id"])
            except Exception:
                pass
            new_items.append(item)
        elif action == "update":
            before = item.get("before") or {}
            try:
                _update_live(ot, item["object_id"], dict(before))
            except Exception as exc:
                raise ValueError(f"撤销更新失败: {exc}") from exc
            new_items.append(item)
        else:  # delete -> 恢复
            before = dict(item.get("before") or {})
            try:
                recreated = _create_live(ot, before)
            except Exception as exc:
                raise ValueError(f"撤销删除失败: {exc}") from exc
            new_items.append({**item, "object_id": recreated["id"], "after": recreated})
    ts = now()
    with write_tx() as conn:
        cur = conn.execute("UPDATE change_set SET status = 'undone', items_json = ?, resolved_at = ? WHERE id = ? AND status = 'applied'", (_dumps(new_items), ts, change_id))
        if cur.rowcount == 0:
            raise ValueError("变更集状态已变化，请刷新")
    events.publish("change_set_resolved", data={"id": change_id, "status": "undone", "origin": row["origin"]})
    return get_change_set(change_id) or {}

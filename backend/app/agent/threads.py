"""agent_thread / agent_message 的存取与对外序列化（run_turn 与 api_agent 共用）。"""
from __future__ import annotations

import json
from typing import Any

from ..db import next_ulid, now, read_conn, write_tx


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


def serialize_agent_message(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "thread_id": row["thread_id"],
        "role": row["role"],
        "content_md": row["content_md"] or "",
        "citations": _loads(row["citations_json"], []),
        "change_set_ids": _loads(row["change_set_ids_json"], []),
        "created_at": row["created_at"],
    }


def serialize_thread(row: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": row["id"],
        "kind": row["kind"],
        "ref_id": row["ref_id"] or "",
        "title": row["title"] or "",
        "state": _loads(row["state_json"], {}),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    keys = set(row.keys()) if hasattr(row, "keys") else set()
    if "message_count" in keys:
        data["message_count"] = int(row["message_count"] or 0)
    if "last_message_at" in keys:
        data["last_message_at"] = row["last_message_at"]
    if "last_message_preview" in keys:
        data["last_message_preview"] = row["last_message_preview"] or ""
    return data


def create_thread(*, kind: str = "assistant", title: str = "", ref_id: str = "", state: dict[str, Any] | None = None) -> dict[str, Any]:
    if kind not in ("assistant", "trip"):
        raise ValueError(f"不支持的线程 kind: {kind}")
    tid = next_ulid()
    ts = now()
    with write_tx() as conn:
        conn.execute(
            "INSERT INTO agent_thread (id, owner_id, kind, ref_id, title, state_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (tid, "local", kind, ref_id or "", (title or "").strip()[:120], json.dumps(state or {}, ensure_ascii=False), ts, ts),
        )
    return get_thread(tid) or {}


def get_thread(thread_id: str) -> dict[str, Any] | None:
    if not thread_id:
        return None
    with read_conn() as conn:
        row = conn.execute(
            "SELECT t.*, (SELECT COUNT(*) FROM agent_message m WHERE m.thread_id = t.id) AS message_count, "
            "(SELECT MAX(created_at) FROM agent_message m WHERE m.thread_id = t.id) AS last_message_at, "
            "(SELECT content_md FROM agent_message m WHERE m.thread_id = t.id ORDER BY created_at DESC, rowid DESC LIMIT 1) AS last_message_preview "
            "FROM agent_thread t WHERE t.id = ? AND t.owner_id = ?",
            (thread_id, "local"),
        ).fetchone()
    if row is None:
        return None
    data = serialize_thread(row)
    preview = str(data.get("last_message_preview") or "").replace("\n", " ").strip()
    data["last_message_preview"] = preview[:80]
    return data


def list_threads(*, kind: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit or 100), 200))
    clauses = ["t.owner_id = ?"]
    params: list[Any] = ["local"]
    if kind:
        clauses.append("t.kind = ?")
        params.append(kind)
    sql = (
        "SELECT t.*, (SELECT COUNT(*) FROM agent_message m WHERE m.thread_id = t.id) AS message_count, "
        "(SELECT MAX(created_at) FROM agent_message m WHERE m.thread_id = t.id) AS last_message_at, "
        "(SELECT content_md FROM agent_message m WHERE m.thread_id = t.id ORDER BY created_at DESC, rowid DESC LIMIT 1) AS last_message_preview "
        f"FROM agent_thread t WHERE {' AND '.join(clauses)} ORDER BY t.updated_at DESC, t.created_at DESC LIMIT ?"
    )
    with read_conn() as conn:
        rows = conn.execute(sql, (*params, limit)).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        data = serialize_thread(row)
        preview = str(data.get("last_message_preview") or "").replace("\n", " ").strip()
        data["last_message_preview"] = preview[:80]
        out.append(data)
    return out


def get_thread_messages(thread_id: str, *, limit: int | None = None) -> list[dict[str, Any]]:
    with read_conn() as conn:
        if limit:
            rows = conn.execute(
                "SELECT * FROM agent_message WHERE thread_id = ? ORDER BY created_at ASC, rowid ASC LIMIT ?",
                (thread_id, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM agent_message WHERE thread_id = ? ORDER BY created_at ASC, rowid ASC",
                (thread_id,),
            ).fetchall()
    return [serialize_agent_message(row) for row in rows]


def recent_messages_for_prompt(thread_id: str, *, limit: int = 24, max_chars: int = 24000) -> list[dict[str, str]]:
    """取最近 N 条消息（时间正序）拼成 OpenAI messages；按字符预算保留最近的内容。"""
    with read_conn() as conn:
        rows = conn.execute(
            "SELECT role, content_md FROM agent_message WHERE thread_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (thread_id, max(1, int(limit))),
        ).fetchall()
    rows = list(reversed(rows))
    picked: list[dict[str, str]] = []
    total = 0
    for row in reversed(rows):
        content = str(row["content_md"] or "")
        if picked and total + len(content) > max_chars:
            break
        picked.append({"role": row["role"], "content": content})
        total += len(content)
    picked.reverse()
    return picked


def update_thread_state(thread_id: str, patch: dict[str, Any], *, title: str | None = None) -> dict[str, Any] | None:
    thread = get_thread(thread_id)
    if thread is None:
        return None
    state = dict(thread.get("state") or {})
    state.update(patch)
    ts = now()
    with write_tx() as conn:
        if title is not None:
            conn.execute("UPDATE agent_thread SET state_json = ?, title = ?, updated_at = ? WHERE id = ?", (json.dumps(state, ensure_ascii=False), title, ts, thread_id))
        else:
            conn.execute("UPDATE agent_thread SET state_json = ?, updated_at = ? WHERE id = ?", (json.dumps(state, ensure_ascii=False), ts, thread_id))
    return get_thread(thread_id)


def add_agent_message(*, thread_id: str, role: str, content_md: str, citations: list[Any] | None = None, change_set_ids: list[str] | None = None, message_id: str | None = None) -> dict[str, Any]:
    """插入一条 agent_message 并 touch 线程；返回序列化消息。"""
    if role not in ("user", "assistant"):
        raise ValueError(f"不支持的 role: {role}")
    mid = message_id or next_ulid()
    ts = now()
    with write_tx() as conn:
        conn.execute(
            "INSERT INTO agent_message (id, owner_id, thread_id, role, content_md, citations_json, change_set_ids_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (mid, "local", thread_id, role, content_md or "", json.dumps(citations or [], ensure_ascii=False), json.dumps(change_set_ids or [], ensure_ascii=False), ts),
        )
        conn.execute("UPDATE agent_thread SET updated_at = ? WHERE id = ?", (ts, thread_id))
    row = {"id": mid, "thread_id": thread_id, "role": role, "content_md": content_md or "", "citations_json": json.dumps(citations or [], ensure_ascii=False), "change_set_ids_json": json.dumps(change_set_ids or [], ensure_ascii=False), "created_at": ts}
    return serialize_agent_message(row)

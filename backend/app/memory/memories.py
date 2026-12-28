"""长期记忆条目（memory_item）：fact / preference 的增查改删、纠正与遗忘。

- 纠正（content 变化）：旧行 superseded 保留旧值，新建 active 行并返回新行；新值 valid_from=now。
- 遗忘：软删 status=deleted，原始消息与来源链不动。
- 写后同步统一检索索引（index_memory）；索引是派生数据，失败只记日志，可 rebuild_all 重建。
"""
from __future__ import annotations

import json
import logging
from typing import Any

from .. import events, timeutil
from ..db import get_owner_id, next_ulid, now, read_conn, write_tx

logger = logging.getLogger("whimnote.memory.memories")

KINDS = ("fact", "preference")
STATUSES = ("active", "superseded", "deleted")
_PATCH_FIELDS = {"kind", "subject", "content", "valid_from", "valid_until", "source_refs", "status"}


# ---------------------------------------------------------------------------
# 序列化 / 校验
# ---------------------------------------------------------------------------

def _loads_refs(value: Any) -> list[dict[str, Any]]:
    if not value:
        return []
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return []
    if isinstance(parsed, list):
        return [dict(item) for item in parsed if isinstance(item, dict)]
    return []


def _coerce_refs(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise ValueError("source_refs 必须是对象数组") from exc
    if not isinstance(value, list):
        raise ValueError("source_refs 必须是对象数组")
    refs: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("source_refs 的每一项必须是对象")
        refs.append(dict(item))
    return refs


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _row_to_dict(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "subject": row["subject"] or "",
        "content": row["content"],
        "valid_from": row["valid_from"],
        "valid_until": row["valid_until"],
        "status": row["status"],
        "source_refs": _loads_refs(row["source_refs_json"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _parse_epoch(value: Any, field: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field} 不能是布尔值")
    try:
        parsed = timeutil.to_epoch(value)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"{field} 无法解析：{value}") from exc
    return int(parsed) if parsed is not None else None


def _validate_window(valid_from: int | None, valid_until: int | None) -> None:
    if valid_from is not None and valid_until is not None and valid_until < valid_from:
        raise ValueError("valid_until 不能早于 valid_from")


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _sync_index(memory_id: str) -> None:
    """写后同步统一索引；索引失败不影响记忆写入（派生数据可由 rebuild_all 恢复）。"""
    try:
        from . import index as index_mod

        index_mod.index_memory(memory_id)
    except Exception:  # noqa: BLE001 - 索引是派生数据，不阻断主流程
        logger.exception("同步记忆索引失败: %s", memory_id)


def _resolve_fields(existing: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """把 patch 合并进现有值并校验；未知字段忽略。"""
    kind = existing["kind"]
    if "kind" in patch:
        kind = str(patch.get("kind") or "").strip().lower()
        if kind not in KINDS:
            raise ValueError("kind 只能是 fact 或 preference")
    subject = existing["subject"]
    if "subject" in patch:
        subject = str(patch.get("subject") or "").strip()
    content = existing["content"]
    if "content" in patch:
        content = str(patch.get("content") or "").strip()
        if not content:
            raise ValueError("记忆内容不能为空")
    valid_from = existing["valid_from"]
    if "valid_from" in patch:
        valid_from = _parse_epoch(patch.get("valid_from"), "valid_from")
    valid_until = existing["valid_until"]
    if "valid_until" in patch:
        valid_until = _parse_epoch(patch.get("valid_until"), "valid_until")
    _validate_window(valid_from, valid_until)
    refs = existing["source_refs"]
    if "source_refs" in patch:
        refs = _coerce_refs(patch.get("source_refs"))
    return {
        "kind": kind,
        "subject": subject,
        "content": content,
        "valid_from": valid_from,
        "valid_until": valid_until,
        "source_refs": refs,
    }


# ---------------------------------------------------------------------------
# 读 / 列表
# ---------------------------------------------------------------------------

def list_memories(status: str | None = "active", subject: str | None = None, q: str | None = None) -> list[dict[str, Any]]:
    """列出记忆。status=active(默认)|superseded|deleted|all；subject 精确筛选；q 按词 LIKE。"""
    raw_status = "active" if status is None else str(status).strip().lower()
    if raw_status == "":
        raw_status = "active"
    clauses: list[str] = ["owner_id = ?"]
    params: list[Any] = [get_owner_id()]
    if raw_status not in ("all", "*"):
        if raw_status not in STATUSES:
            raise ValueError(f"不支持的记忆状态：{status}")
        clauses.append("status = ?")
        params.append(raw_status)
    subject_text = str(subject).strip() if subject is not None else ""
    if subject_text:
        clauses.append("subject = ?")
        params.append(subject_text)
    terms = [term for term in str(q or "").strip().split() if term]
    for term in terms:
        pattern = f"%{_escape_like(term)}%"
        clauses.append("(subject LIKE ? ESCAPE '\\' OR content LIKE ? ESCAPE '\\')")
        params.extend([pattern, pattern])
    sql = (
        "SELECT * FROM memory_item WHERE "
        + " AND ".join(clauses)
        + " ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'superseded' THEN 1 ELSE 2 END, "
        "subject COLLATE NOCASE ASC, created_at DESC, id DESC"
    )
    with read_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_dict(row) for row in rows]


def get_memory(memory_id: str) -> dict[str, Any] | None:
    mid = str(memory_id or "").strip()
    if not mid:
        return None
    with read_conn() as conn:
        row = conn.execute(
            "SELECT * FROM memory_item WHERE id = ? AND owner_id = ?", (mid, get_owner_id())
        ).fetchone()
    return _row_to_dict(row) if row is not None else None


# ---------------------------------------------------------------------------
# 写：创建 / 更新（纠正）/ 遗忘（软删）
# ---------------------------------------------------------------------------

def create_memory(data: dict[str, Any]) -> dict[str, Any]:
    """新建一条 active 记忆。kind=fact|preference，content 必填；source_refs 可为空列表。"""
    if not isinstance(data, dict):
        raise ValueError("记忆数据必须是对象")
    kind = str(data.get("kind") or "fact").strip().lower()
    if kind not in KINDS:
        raise ValueError("kind 只能是 fact 或 preference")
    subject = str(data.get("subject") or "").strip()
    content = str(data.get("content") or "").strip()
    if not content:
        raise ValueError("记忆内容不能为空")
    valid_from = _parse_epoch(data.get("valid_from"), "valid_from")
    valid_until = _parse_epoch(data.get("valid_until"), "valid_until")
    _validate_window(valid_from, valid_until)
    refs = _coerce_refs(data.get("source_refs"))
    owner = get_owner_id()
    memory_id = next_ulid()
    ts = now()
    with write_tx() as conn:
        conn.execute(
            "INSERT INTO memory_item (id, owner_id, kind, subject, content, valid_from, valid_until, "
            "status, source_refs_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
            (memory_id, owner, kind, subject, content, valid_from, valid_until, _dumps(refs), ts, ts),
        )
    _sync_index(memory_id)
    events.publish("memory_changed", data={"id": memory_id, "action": "created", "status": "active"})
    created = get_memory(memory_id)
    if created is None:  # pragma: no cover - 刚插入不可能缺失
        raise RuntimeError("创建记忆后未能读取")
    return created


def _patch_in_place(existing: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    ts = now()
    with write_tx() as conn:
        cur = conn.execute(
            "UPDATE memory_item SET kind = ?, subject = ?, content = ?, valid_from = ?, valid_until = ?, "
            "source_refs_json = ?, updated_at = ? WHERE id = ? AND owner_id = ? AND status = 'active'",
            (
                values["kind"],
                values["subject"],
                values["content"],
                values["valid_from"],
                values["valid_until"],
                _dumps(values["source_refs"]),
                ts,
                existing["id"],
                get_owner_id(),
            ),
        )
        if cur.rowcount == 0:
            raise ValueError("记忆状态已变化，请刷新后再试")
    _sync_index(existing["id"])
    events.publish(
        "memory_changed", data={"id": existing["id"], "action": "updated", "status": "active"}
    )
    updated = get_memory(existing["id"])
    return updated if updated is not None else existing


def _correct_memory(existing: dict[str, Any], values: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """content 变化：旧行 superseded 保留，新建 active 行并返回新行（valid_from=now）。"""
    ts = now()
    new_id = next_ulid()
    if "valid_from" in patch and patch.get("valid_from") not in (None, ""):
        new_valid_from = values["valid_from"]
    else:
        new_valid_from = ts
    if "valid_until" in patch:
        new_valid_until = values["valid_until"]
    else:
        old_until = existing["valid_until"]
        new_valid_until = old_until if old_until is None or old_until >= ts else None
    _validate_window(new_valid_from, new_valid_until)
    owner = get_owner_id()
    with write_tx() as conn:
        cur = conn.execute(
            "UPDATE memory_item SET status = 'superseded', updated_at = ? "
            "WHERE id = ? AND owner_id = ? AND status = 'active'",
            (ts, existing["id"], owner),
        )
        if cur.rowcount == 0:
            raise ValueError("记忆状态已变化，请刷新后再试")
        conn.execute(
            "INSERT INTO memory_item (id, owner_id, kind, subject, content, valid_from, valid_until, "
            "status, source_refs_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
            (
                new_id,
                owner,
                values["kind"],
                values["subject"],
                values["content"],
                new_valid_from,
                new_valid_until,
                _dumps(values["source_refs"]),
                ts,
                ts,
            ),
        )
    _sync_index(existing["id"])
    _sync_index(new_id)
    events.publish(
        "memory_changed",
        data={
            "id": new_id,
            "previous_id": existing["id"],
            "action": "corrected",
            "status": "active",
        },
    )
    corrected = get_memory(new_id)
    if corrected is None:  # pragma: no cover
        raise RuntimeError("纠正记忆后未能读取新行")
    return corrected


def _find_successors(conn: Any, old_id: str, old_updated_at: int, owner: str) -> list[str]:
    """尽力找出 supersede 旧行时产生的后继行（依赖同秒时间戳链），供撤销恢复使用。"""
    if not old_updated_at:
        return []
    visited: set[str] = {old_id}
    pending: list[int] = [int(old_updated_at)]
    successors: list[str] = []
    while pending:
        cutoff = pending.pop(0)
        rows = conn.execute(
            "SELECT id, status, updated_at FROM memory_item "
            "WHERE owner_id = ? AND created_at = ? AND status IN ('active', 'superseded')",
            (owner, cutoff),
        ).fetchall()
        for row in rows:
            candidate_id = row["id"]
            if candidate_id in visited:
                continue
            visited.add(candidate_id)
            successors.append(candidate_id)
            if row["status"] == "superseded":
                updated_at = int(row["updated_at"] or 0)
                if updated_at and updated_at != cutoff:
                    pending.append(updated_at)
    return successors


def _restore_memory(existing: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """撤销纠正/恢复：把旧行重新置为 active，并 supersede 它当时产生且仍生效的后继行。"""
    values = _resolve_fields(existing, patch)
    owner = get_owner_id()
    old_id = existing["id"]
    old_updated_at = int(existing["updated_at"] or 0)
    ts = now()
    with write_tx() as conn:
        row = conn.execute(
            "SELECT status, updated_at FROM memory_item WHERE id = ? AND owner_id = ?", (old_id, owner)
        ).fetchone()
        if row is None:
            raise ValueError("记忆不存在")
        if row["status"] == "active":
            # 已经恢复（或并发恢复）：只需确保字段一致
            conn.execute(
                "UPDATE memory_item SET kind = ?, subject = ?, content = ?, valid_from = ?, valid_until = ?, "
                "source_refs_json = ?, updated_at = ? WHERE id = ? AND owner_id = ?",
                (
                    values["kind"],
                    values["subject"],
                    values["content"],
                    values["valid_from"],
                    values["valid_until"],
                    _dumps(values["source_refs"]),
                    ts,
                    old_id,
                    owner,
                ),
            )
            successors: list[str] = []
        else:
            successors = _find_successors(conn, old_id, old_updated_at, owner)
            for successor_id in successors:
                conn.execute(
                    "UPDATE memory_item SET status = 'superseded', updated_at = ? "
                    "WHERE id = ? AND owner_id = ? AND status = 'active'",
                    (ts, successor_id, owner),
                )
            conn.execute(
                "UPDATE memory_item SET kind = ?, subject = ?, content = ?, valid_from = ?, valid_until = ?, "
                "source_refs_json = ?, status = 'active', updated_at = ? WHERE id = ? AND owner_id = ?",
                (
                    values["kind"],
                    values["subject"],
                    values["content"],
                    values["valid_from"],
                    values["valid_until"],
                    _dumps(values["source_refs"]),
                    ts,
                    old_id,
                    owner,
                ),
            )
    for affected_id in [old_id, *successors]:
        _sync_index(affected_id)
    events.publish("memory_changed", data={"id": old_id, "action": "restored", "status": "active"})
    restored = get_memory(old_id)
    return restored if restored is not None else existing


def update_memory(memory_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    """更新记忆。

    - content 变化：旧行 superseded，新建 active 行并返回新行；其他字段可原地 patch。
    - patch.status='active' 作用于 superseded 行时用于撤销恢复（changes.undo_change_set）。
    """
    if not isinstance(patch, dict):
        raise ValueError("patch 必须是对象")
    existing = get_memory(memory_id)
    if existing is None:
        raise ValueError("记忆不存在")
    status_patch = patch.get("status")
    status_patch_norm = str(status_patch).strip().lower() if status_patch is not None else None
    if existing["status"] != "active":
        if status_patch_norm == "active":
            return _restore_memory(existing, patch)
        raise ValueError("只有生效中的记忆可以修改；已失效或已删除的记忆请先恢复或新建")
    if status_patch_norm is not None and status_patch_norm != "active":
        raise ValueError("不支持通过 update_memory 修改 status；请使用 delete_memory")
    if not any(key in patch for key in _PATCH_FIELDS):
        return existing
    values = _resolve_fields(existing, patch)
    if values["content"] != existing["content"]:
        return _correct_memory(existing, values, patch)
    mutable_fields = ("kind", "subject", "content", "valid_from", "valid_until", "source_refs")
    if not any(key in patch for key in mutable_fields):
        return existing
    return _patch_in_place(existing, values)


def delete_memory(memory_id: str) -> dict[str, Any]:
    """遗忘：软删 status=deleted（幂等）；同步移出检索索引。不存在抛 ValueError。"""
    existing = get_memory(memory_id)
    if existing is None:
        raise ValueError("记忆不存在")
    if existing["status"] == "deleted":
        _sync_index(existing["id"])
        return existing
    ts = now()
    with write_tx() as conn:
        cur = conn.execute(
            "UPDATE memory_item SET status = 'deleted', updated_at = ? WHERE id = ? AND owner_id = ?",
            (ts, existing["id"], get_owner_id()),
        )
        if cur.rowcount == 0:
            raise ValueError("记忆不存在")
    _sync_index(existing["id"])
    events.publish(
        "memory_changed", data={"id": existing["id"], "action": "deleted", "status": "deleted"}
    )
    deleted = get_memory(existing["id"])
    return deleted if deleted is not None else {**existing, "status": "deleted", "updated_at": ts}

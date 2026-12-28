"""收件箱抽取（v0.6）：随手记录 → 0–3 条 pending change_set 建议。

不猜不编造：LLM 只负责提出候选；服务端校验 kind/字段/时间后逐条建 change_set(origin=inbox, pending)。
幂等：同一 message 已有 change_set 时不再重复创建；LLM 失败/mock 返回 []，不崩溃。
"""
from __future__ import annotations

import logging
from typing import Any

from .. import changes
from ..config import get_settings
from ..db import get_owner_id, next_ulid, now, read_conn, write_tx
from ..settings_service import get_llm_config
from ..timeutil import to_epoch
from .context import INBOX_EXTRACT_PROMPT_VERSION, time_context

logger = logging.getLogger("whimnote.agent.inbox")

_FALLBACK_INBOX_SYSTEM = (
    "你是 WhimNote 的收件箱抽取器。只输出 JSON 对象：{\"suggestions\": []}。"
    "每条建议形如 {\"kind\":\"task|promise|waiting|reminder|calendar_event|memory\", \"title\":\"...\", ...}，最多 3 条；无明确可执行内容时输出空数组。"
)


def serialize_message(row: Any) -> dict[str, Any]:
    data = dict(row)
    return {
        "id": data["id"],
        "capture_session_id": data.get("capture_session_id"),
        "seq": data.get("seq"),
        "role": data.get("role") or "user",
        "kind": data.get("kind") or "text",
        "text": data.get("text") or "",
        "derived_text": data.get("derived_text") or "",
        "source_url": data.get("source_url") or "",
        "source_title": data.get("source_title") or "",
        "inbox_state": data.get("inbox_state") or "kept",
        "status": data.get("status") or "ready",
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }


def get_inbox_message(message_id: str) -> dict[str, Any] | None:
    mid = str(message_id or "").strip()
    if not mid:
        return None
    with read_conn() as conn:
        row = conn.execute("SELECT * FROM message WHERE id = ? AND owner_id = ?", (mid, get_owner_id())).fetchone()
    return dict(row) if row is not None else None


def inbox_extract_available() -> bool:
    """当前是否有必要入队 inbox_extract：开关打开且真实 LLM 可用（mock/未配置都不入队，避免无效重试）。"""
    try:
        if not get_settings().inbox_extract_enabled:
            return False
        config = get_llm_config()
        if config.mock:
            return False
        return bool(config.configured)
    except Exception:  # noqa: BLE001
        return False


def _index_message(message_id: str) -> None:
    try:
        from ..memory import index as memory_index
        memory_index.index_message(message_id)
    except Exception:  # noqa: BLE001 - 索引是派生数据；失败不影响收件
        logger.debug("索引收件箱消息失败（已忽略）", exc_info=True)


def _enqueue_extract(message_id: str) -> str | None:
    if not inbox_extract_available():
        return None
    try:
        from ..jobs import enqueue_job
        return enqueue_job("inbox_extract", f"inbox:{message_id}", {"message_id": message_id})
    except Exception:  # noqa: BLE001
        logger.warning("入队 inbox_extract 失败（不影响收件）", exc_info=True)
        return None


def create_inbox_message(text: Any) -> dict[str, Any]:
    """写一条 standalone message（capture_session_id NULL、seq NULL、inbox_state=new）→ 索引 → 入队抽取。"""
    cleaned = str(text or "").strip()
    if not cleaned:
        raise ValueError("收件内容不能为空")
    if len(cleaned) > 20000:
        raise ValueError("收件内容过长（最多 20000 字）")
    mid = next_ulid()
    ts = now()
    with write_tx() as conn:
        conn.execute(
            "INSERT INTO message (id, owner_id, capture_session_id, seq, client_msg_id, role, kind, text, derived_text, "
            "source_url, source_title, inbox_state, status, created_at, updated_at) "
            "VALUES (?, ?, NULL, NULL, NULL, 'user', 'text', ?, '', '', '', 'new', 'ready', ?, ?)",
            (mid, get_owner_id(), cleaned, ts, ts),
        )
    _index_message(mid)
    job_id = _enqueue_extract(mid)
    row = get_inbox_message(mid)
    return {"message": serialize_message(row) if row is not None else {"id": mid, "text": cleaned, "inbox_state": "new"}, "job_id": job_id}


def set_inbox_state(message_id: str, state: str) -> dict[str, Any] | None:
    mid = str(message_id or "").strip()
    if state not in ("new", "kept", "archived"):
        raise ValueError("inbox_state 只能是 new / kept / archived")
    row = get_inbox_message(mid)
    if row is None or row.get("capture_session_id"):
        return None
    with write_tx() as conn:
        conn.execute("UPDATE message SET inbox_state = ?, updated_at = ? WHERE id = ? AND owner_id = ?", (state, now(), mid, get_owner_id()))
    updated = get_inbox_message(mid)
    return serialize_message(updated) if updated is not None else None


def list_inbox(*, state: str = "new", limit: int = 50) -> list[dict[str, Any]]:
    """收件箱列表：每条消息附带它的 change_set 建议（pending/rejected/applied 等）。"""
    limit = max(1, min(int(limit or 50), 200))
    state_value = str(state or "new").strip().lower() or "new"
    with read_conn() as conn:
        if state_value in ("all", "any", ""):
            rows = conn.execute(
                "SELECT * FROM message WHERE owner_id = ? AND capture_session_id IS NULL AND status != 'deleted' "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (get_owner_id(), limit),
            ).fetchall()
        else:
            if state_value not in ("new", "kept", "archived"):
                raise ValueError("state 只能是 new / kept / archived / all")
            rows = conn.execute(
                "SELECT * FROM message WHERE owner_id = ? AND capture_session_id IS NULL AND inbox_state = ? AND status != 'deleted' "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (get_owner_id(), state_value, limit),
            ).fetchall()
    items: list[dict[str, Any]] = []
    for row in rows:
        message = serialize_message(row)
        message_changes = changes.list_change_sets(message_id=message["id"], limit=50)
        message_changes.sort(key=lambda c: (c.get("created_at") or 0, c.get("id") or ""))
        items.append({"message": message, "changes": message_changes})
    return items


def _message_ref(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "message",
        "id": row["id"],
        "session_id": row.get("capture_session_id"),
        "seq": row.get("seq"),
        "quote": str(row.get("text") or "")[:80],
    }


def _build_extract_payload(row: dict[str, Any]) -> dict[str, Any]:
    tc = time_context()
    attachments: list[dict[str, Any]] = []
    try:
        with read_conn() as conn:
            att_rows = conn.execute(
                "SELECT a.orig_name, a.mime, a.text_content, a.caption FROM message_attachment ma "
                "JOIN attachment a ON a.id = ma.attachment_id WHERE ma.message_id = ? ORDER BY ma.ordinal",
                (row["id"],),
            ).fetchall()
        for att in att_rows[:3]:
            attachments.append({
                "name": att["orig_name"] or "",
                "mime": att["mime"] or "",
                "text": str(att["text_content"] or "")[:1200],
                "caption": att["caption"] or "",
            })
    except Exception:  # noqa: BLE001
        attachments = []
    return {
        "now": tc["now"],
        "now_local": tc["local"],
        "date": tc["date"],
        "time": tc["time"],
        "weekday": tc["weekday"],
        "timezone": tc["timezone"],
        "message": {
            "id": row["id"],
            "text": str(row.get("text") or row.get("derived_text") or "")[:6000],
            "created_at": row.get("created_at"),
            "source_url": row.get("source_url") or "",
            "source_title": row.get("source_title") or "",
            "attachments": attachments,
        },
    }


def _pick(*values: Any) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _short(value: Any, limit: int = 28) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def _build_suggestion(raw: Any, source_text: str = "") -> dict[str, Any] | None:
    """把 LLM 的一条建议校验/规整为 change_set item；非法（未知 kind/缺必填/时间坏）返回 None 丢弃。"""
    if not isinstance(raw, dict):
        return None
    kind_raw = str(raw.get("kind") or "").strip().lower()
    aliases = {
        "task": "task", "todo": "task", "promise": "promise", "waiting": "waiting",
        "reminder": "reminder", "calendar_event": "calendar_event", "event": "calendar_event",
        "calendar": "calendar_event", "memory": "memory", "memory_item": "memory",
    }
    kind = aliases.get(kind_raw, "")
    if not kind:
        return None
    title = _pick(raw.get("title"))
    content = _pick(raw.get("content"))
    detail = _pick(raw.get("detail"))
    subject = _pick(raw.get("subject"))
    excerpt = _short(source_text, 60)
    tz = get_settings().timezone
    if kind in ("task", "promise", "waiting"):
        task_title = _pick(title, content)
        if not task_title:
            return None
        after: dict[str, Any] = {"title": task_title[:200], "kind": kind}
        if detail or (content and content != task_title):
            after["detail"] = (detail or content)[:4000]
        if subject:
            after["counterparty"] = subject[:120]
        due_raw = raw.get("due_at") if raw.get("due_at") not in (None, "") else raw.get("remind_at")
        if due_raw not in (None, ""):
            try:
                after["due_at"] = int(to_epoch(due_raw))
            except ValueError:
                return None
        label = {"task": "任务", "promise": "承诺", "waiting": "等待"}[kind]
        summary = f"来自收件箱：{excerpt}\n- {label}：{task_title}"
        if after.get("due_at"):
            from ..timeutil import iso_local
            summary += f"\n- 截止：{iso_local(after['due_at'])}"
        return {"object_type": "task", "kind": kind, "after": after, "title": f"收件箱建议 · {label}：{_short(task_title)}", "summary_md": summary}
    if kind == "reminder":
        text = _pick(title, content, detail)
        remind_raw = raw.get("remind_at") if raw.get("remind_at") not in (None, "") else raw.get("due_at")
        if not text or remind_raw in (None, ""):
            return None
        try:
            remind_at = int(to_epoch(remind_raw))
        except ValueError:
            return None
        after = {"text": text[:300], "remind_at": remind_at, "timezone": tz}
        from ..timeutil import iso_local
        return {
            "object_type": "reminder", "kind": kind, "after": after,
            "title": f"收件箱建议 · 提醒：{_short(text)}",
            "summary_md": f"来自收件箱：{excerpt}\n- 提醒：{text}\n- 时间：{iso_local(remind_at)}",
        }
    if kind == "calendar_event":
        ev_title = _pick(title, content)
        start_raw = raw.get("start_at") if raw.get("start_at") not in (None, "") else raw.get("remind_at")
        if not ev_title or start_raw in (None, ""):
            return None
        try:
            start_at = int(to_epoch(start_raw))
        except ValueError:
            return None
        end_at: int | None = None
        if raw.get("end_at") not in (None, ""):
            try:
                end_at = int(to_epoch(raw.get("end_at")))
            except ValueError:
                return None
            if end_at < start_at:
                return None
        if end_at is None:
            end_at = start_at + 3600
        after = {
            "title": ev_title[:200], "start_at": start_at, "end_at": end_at,
            "all_day": 0, "timezone": tz,
        }
        if detail or (content and content != ev_title):
            after["notes"] = (detail or content)[:2000]
        if subject:
            after["location"] = subject[:200]
        from ..timeutil import iso_local
        return {
            "object_type": "calendar_event", "kind": kind, "after": after,
            "title": f"收件箱建议 · 日程：{_short(ev_title)}",
            "summary_md": f"来自收件箱：{excerpt}\n- 日程：{ev_title}\n- 时间：{iso_local(start_at)} → {iso_local(end_at)}",
        }
    if kind == "memory":
        mem_content = _pick(content, title, detail)
        if not mem_content:
            return None
        mem_kind = str(raw.get("memory_kind") or raw.get("memory_type") or "fact").strip().lower()
        if mem_kind not in ("fact", "preference"):
            mem_kind = "fact"
        after = {"kind": mem_kind, "subject": subject[:120], "content": mem_content[:1000]}
        return {
            "object_type": "memory_item", "kind": kind, "after": after,
            "title": f"收件箱建议 · 记忆：{_short(mem_content)}",
            "summary_md": f"来自收件箱：{excerpt}\n- 记住：{mem_content}" + (f"\n- 主题：{subject}" if subject else ""),
        }
    return None


async def extract_inbox_message(message_id: str) -> list[dict[str, Any]]:
    """对一条收件箱消息做抽取，返回创建的 change_set 列表（幂等：已有建议则不重复）。

    LLM 未配置/失败/mock 输出无建议时返回 []，不抛异常（job 不会无限重试）。
    """
    mid = str(message_id or "").strip()
    if not mid:
        return []
    row = get_inbox_message(mid)
    if row is None:
        return []
    existing = changes.list_change_sets(message_id=mid, limit=50)
    if existing:
        existing.sort(key=lambda c: (c.get("created_at") or 0, c.get("id") or ""))
        return existing
    text = str(row.get("text") or row.get("derived_text") or "").strip()
    if not text and not row.get("source_url"):
        return []
    try:
        from ..prompts import load_prompt
        system = load_prompt("inbox_extract_system")
    except Exception:  # noqa: BLE001 - 提示词缺失时退回最小规则（无建议）
        system = _FALLBACK_INBOX_SYSTEM
    payload = _build_extract_payload(row)
    try:
        from .. import llm
        data = await llm.chat_json(
            "inbox_extract", system, payload, tier="fast", prompt_version=INBOX_EXTRACT_PROMPT_VERSION,
        )
    except Exception as exc:  # noqa: BLE001 - LLM 不可用/失败 → 空建议，不崩不无限重试
        logger.warning("收件箱抽取失败（返回空建议）：%s", exc)
        return []
    if not isinstance(data, dict):
        return []
    suggestions = data.get("suggestions")
    if not isinstance(suggestions, list):
        return []
    created: list[dict[str, Any]] = []
    for index, raw in enumerate(suggestions):
        if len(created) >= 3:
            break
        try:
            built = _build_suggestion(raw, source_text=text)
        except Exception:  # noqa: BLE001 - 单条非法不拖垮整批
            logger.debug("丢弃非法收件箱建议", exc_info=True)
            continue
        if not built:
            continue
        try:
            cs = changes.create_change_set(
                origin="inbox",
                items=[{"action": "create", "object_type": built["object_type"], "after": built["after"]}],
                title=built["title"],
                summary_md=built["summary_md"],
                source_refs=[_message_ref(row)],
                message_id=mid,
                idempotency_key=f"inbox:{mid}:{index}:{built['kind']}",
                apply_now=False,
            )
        except Exception as exc:  # noqa: BLE001 - 例如 service 校验失败：跳过该条
            logger.warning("创建收件箱建议失败（跳过）：%s", exc)
            continue
        created.append(cs)
    return created


async def handle_inbox_extract_job(payload: dict[str, Any]) -> dict[str, Any]:
    """jobs.py dispatch 入口：payload={message_id}。失败/不可用返回 0 条，不留下无限重试 job。"""
    data = payload if isinstance(payload, dict) else {}
    message_id = str(data.get("message_id") or data.get("id") or "").strip()
    if not message_id:
        raise ValueError("inbox_extract 任务缺少 message_id")
    created = await extract_inbox_message(message_id)
    return {"message_id": message_id, "change_sets": [cs["id"] for cs in created], "count": len(created)}

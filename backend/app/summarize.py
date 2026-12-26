import json
import re
import time
from typing import Any

from . import db, events
from .budget import (
    estimate_payload_tokens,
    estimate_tokens,
    plan_message_groups,
    plan_summary_groups,
)
from .config import get_settings
from .db import next_ulid, now, read_conn, write_tx
from .labels import LABEL_BY_VALUE, normalize_labels
from .llm import LLMError, chat_json, model_for
from .prompts import (
    CHECKPOINT_PROMPT_VERSION,
    ROLLING_PROMPT_VERSION,
    ROLLUP_PROMPT_VERSION,
    SEGMENT_PROMPT_VERSION,
    load_prompt,
    with_summary_preference,
)

_URL_RE = re.compile(r"https?://[^\s<>\"'）)\]】]+")
_TRAILING_PUNCT = ".,;:!?，。；：！？、)"


class CheckpointError(RuntimeError):
    """无法生成或读取续接要点（纪要不存在/还没有总结）。"""


def format_ts(ts: int | None) -> str:
    if not ts:
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if value is None:
        return ""
    return str(value).strip()


def _as_str_list(values: Any) -> list[str]:
    items: list[str] = []
    if not isinstance(values, list):
        return items
    for value in values:
        if isinstance(value, dict):
            text = _as_text(value.get("text") or value.get("decision") or value.get("question") or value.get("task"))
        else:
            text = _as_text(value)
        if text:
            items.append(text)
    return items


def _as_topics(values: Any) -> list[dict[str, Any]]:
    topics: list[dict[str, Any]] = []
    if not isinstance(values, list):
        return topics
    for value in values:
        if isinstance(value, str):
            title, points = "议题", [value.strip()]
        elif isinstance(value, dict):
            title = _as_text(value.get("title")) or "议题"
            points = _as_str_list(value.get("points"))
        else:
            continue
        topics.append({"title": title, "points": [p for p in points if p] or ["暂无要点"]})
    return topics


def _as_action_items(values: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if not isinstance(values, list):
        return items
    for value in values:
        if isinstance(value, dict):
            task = _as_text(value.get("task") or value.get("item") or value.get("text"))
            owner = _as_text(value.get("owner")) or None
            due = _as_text(value.get("due")) or None
        else:
            task, owner, due = _as_text(value), None, None
        if task:
            items.append({"task": task, "owner": owner, "due": due})
    return items


def _as_sources(values: Any) -> list[int]:
    sources: list[int] = []
    if isinstance(values, list):
        for value in values:
            try:
                number = int(value)
            except (TypeError, ValueError):
                continue
            if number > 0 and number not in sources:
                sources.append(number)
    return sources


def normalize_summary(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise LLMError("总结结果不是 JSON 对象", error_type="invalid_json")
    return {
        "overview": _as_text(raw.get("overview")) or "（模型未返回概述）",
        "topics": _as_topics(raw.get("topics")),
        "decisions": _as_str_list(raw.get("decisions")),
        "action_items": _as_action_items(raw.get("action_items")),
        "open_questions": _as_str_list(raw.get("open_questions")),
        "sources": _as_sources(raw.get("sources")),
    }


def normalize_checkpoint(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise LLMError("续接要点结果不是 JSON 对象", error_type="invalid_json")
    progress = raw.get("progress") if isinstance(raw.get("progress"), dict) else {}
    next_steps = _as_str_list(raw.get("next_steps"))
    if not next_steps:
        actions = _as_action_items(raw.get("action_items"))
        next_steps = [str(item.get("task")) for item in actions if item.get("task")]
    return {
        "goal": _as_text(raw.get("goal")) or "（模型未返回目标）",
        "constraints": _as_str_list(raw.get("constraints")),
        "progress": {
            "done": _as_str_list(progress.get("done")),
            "in_progress": _as_str_list(progress.get("in_progress")),
            "blocked": _as_str_list(progress.get("blocked")),
        },
        "key_decisions": _as_str_list(raw.get("key_decisions")),
        "next_steps": next_steps,
        "open_questions": _as_str_list(raw.get("open_questions")),
        "critical_context": _as_str_list(raw.get("critical_context")),
        "sources": _as_sources(raw.get("sources")),
    }


def render_markdown(title: str, content: dict[str, Any], session: dict[str, Any],
                    version: int | None = None) -> str:
    started = format_ts(session.get("started_at"))
    archived_at = session.get("archived_at")
    if session.get("status") == "archived" and archived_at:
        time_range = f"{started} - {format_ts(archived_at)}"
        state = "已归档"
    else:
        time_range = f"{started} - 记录中"
        state = "记录中"
    lines = [
        f"# {title}",
        "",
        f"- 时间：{time_range}",
        f"- 状态：{state}",
    ]
    if version:
        lines.append(f"- 总结：第 {version} 版")
    context = (session.get("context_text") or "").strip()
    if context:
        lines.append(f"- 背景 / 主题：{context}")
    lines.extend([
        f"- 记录来源：WhimNote · 共 {session.get('head_seq', 0)} 条记录",
        "",
        "## 概述",
        content.get("overview") or "",
        "",
    ])
    topics = content.get("topics") or []
    if topics:
        lines.extend(["## 议题与要点", ""])
        for index, topic in enumerate(topics, 1):
            lines.append(f"### {index}. {topic.get('title') or '议题'}")
            for point in topic.get("points") or []:
                lines.append(f"- {point}")
            lines.append("")
    decisions = content.get("decisions") or []
    if decisions:
        lines.extend(["## 决议", ""])
        lines.extend([f"- {item}" for item in decisions])
        lines.append("")
    actions = content.get("action_items") or []
    if actions:
        lines.extend(["## 待办", ""])
        for item in actions:
            detail = f"- {item.get('task')}"
            extra = []
            if item.get("owner"):
                extra.append(f"负责人：{item['owner']}")
            if item.get("due"):
                extra.append(f"截止：{item['due']}")
            if extra:
                detail += "（" + "；".join(extra) + "）"
            lines.append(detail)
        lines.append("")
    questions = content.get("open_questions") or []
    if questions:
        lines.extend(["## 待确认", ""])
        lines.extend([f"- {item}" for item in questions])
        lines.append("")
    sources = content.get("sources") or []
    if sources:
        lines.extend(["## 来源", "", " ".join(f"[消息 #{seq}]" for seq in sources), ""])
    return "\n".join(lines).rstrip() + "\n"


def render_checkpoint_markdown(content: dict[str, Any]) -> str:
    """把续接要点渲染成可读摘要，用于新会话背景（继承上一场）。"""
    lines: list[str] = []
    goal = _as_text(content.get("goal"))
    if goal:
        lines.append(f"- 目标：{goal}")
    constraints = _as_str_list(content.get("constraints"))
    if constraints:
        lines.append("- 约束：" + "；".join(constraints))
    progress = content.get("progress") if isinstance(content.get("progress"), dict) else {}
    for key, label in (("done", "已完成"), ("in_progress", "进行中"), ("blocked", "阻塞/风险")):
        items = _as_str_list(progress.get(key))
        if items:
            lines.append(f"- {label}：" + "；".join(items))
    for key, label in (
        ("key_decisions", "关键决议"),
        ("next_steps", "下一步"),
        ("open_questions", "待确认"),
        ("critical_context", "关键上下文"),
    ):
        items = _as_str_list(content.get(key))
        if items:
            lines.append(f"- {label}：" + "；".join(items))
    sources = _as_sources(content.get("sources"))
    if sources:
        lines.append("- 来源：" + " ".join(f"消息 #{seq}" for seq in sources))
    return "\n".join(lines)


def _load_session(conn: Any, session_id: str) -> Any:
    return conn.execute("SELECT * FROM capture_session WHERE id = ?", (session_id,)).fetchone()


def _artifact_by_id(conn: Any, artifact_id: str | None) -> Any:
    if not artifact_id:
        return None
    return conn.execute("SELECT * FROM summary_artifact WHERE id = ?", (artifact_id,)).fetchone()


def _valid_seqs(conn: Any, session_id: str) -> set[int]:
    rows = conn.execute(
        "SELECT seq FROM message WHERE capture_session_id = ? AND seq IS NOT NULL",
        (session_id,),
    ).fetchall()
    return {int(row["seq"]) for row in rows}


def _attachment_rows(conn: Any, message_id: str) -> list[Any]:
    return conn.execute(
        "SELECT a.*, ma.usage_mode AS ma_usage_mode, ma.resolved_role AS ma_resolved_role "
        "FROM message_attachment ma JOIN attachment a ON a.id = ma.attachment_id "
        "WHERE ma.message_id = ? ORDER BY ma.ordinal",
        (message_id,),
    ).fetchall()


def _labels_by_message(conn: Any, message_ids: list[str]) -> dict[str, list[str]]:
    if not message_ids:
        return {}
    placeholders = ",".join("?" for _ in message_ids)
    rows = conn.execute(
        f"SELECT message_id, label FROM message_label WHERE message_id IN ({placeholders})",
        tuple(message_ids),
    ).fetchall()
    grouped: dict[str, list[str]] = {}
    for row in rows:
        grouped.setdefault(row["message_id"], []).append(row["label"])
    return {message_id: normalize_labels(labels) for message_id, labels in grouped.items()}


def _message_payload(conn: Any, row: Any, labels_by_message: dict[str, list[str]] | None = None) -> dict[str, Any]:
    labels = (labels_by_message or {}).get(row["id"], [])
    attachments = []
    for item in _attachment_rows(conn, row["id"]):
        is_image = item["mime"].startswith("image/")
        role = item["ma_resolved_role"]
        is_source_image = is_image and role == "source"
        text = (item["vision_text"] if is_source_image else "") or (item["text_content"] or "")
        attachments.append({
            "attachment_id": item["id"],
            "name": item["orig_name"],
            "mime": item["mime"],
            "parse_status": item["parse_status"],
            "role": role if is_image else "attachment",
            "usage_mode": item["ma_usage_mode"],
            "vision_status": item["vision_status"],
            "text": text[:3000],
        })
    payload: dict[str, Any] = {
        "seq": row["seq"],
        "time": format_ts(row["created_at"]),
        "text": row["text"],
        "attachments": attachments,
    }
    if labels:
        payload["labels"] = labels
    source_url = (row["source_url"] or "").strip() if "source_url" in row.keys() else ""
    if source_url:
        payload["source_url"] = source_url
        payload["source_title"] = (row["source_title"] or "").strip() if "source_title" in row.keys() else ""
    return payload


def _load_message_payloads(conn: Any, rows: list[Any]) -> list[dict[str, Any]]:
    labels_map = _labels_by_message(conn, [row["id"] for row in rows])
    return [_message_payload(conn, row, labels_map) for row in rows]


def _collect_anchors(payloads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """从消息 payload 确定性提取可回溯锚点（消息 seq / 附件文件名 / URL / 网页标题 / 用户标签）。"""
    anchors: list[dict[str, Any]] = []
    seen: set[tuple[str, str, Any]] = set()

    def add(kind: str, value: str, seq: Any, **extra: Any) -> None:
        text_value = str(value or "").strip()
        if not text_value and kind != "message":
            return
        key = (kind, text_value, seq)
        if key in seen:
            return
        seen.add(key)
        item: dict[str, Any] = {"kind": kind, "value": text_value, "seq": seq}
        item.update(extra)
        anchors.append(item)

    for payload in payloads:
        seq = payload.get("seq")
        if isinstance(seq, int):
            add("message", f"#{seq}", seq)
        text = str(payload.get("text") or "")
        for match in _URL_RE.finditer(text):
            add("url", match.group(0).rstrip(_TRAILING_PUNCT), seq)
        source_url = str(payload.get("source_url") or "").strip()
        if source_url:
            add("url", source_url, seq)
        source_title = str(payload.get("source_title") or "").strip()
        if source_title:
            add("source", source_title, seq)
        for attachment in payload.get("attachments") or []:
            add("file", str(attachment.get("name") or ""), seq)
        for label in payload.get("labels") or []:
            add("label", label, seq, label=LABEL_BY_VALUE.get(label, label))
    return anchors


def _merge_anchors(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for group in groups:
        for anchor in group or []:
            if not isinstance(anchor, dict):
                continue
            key = (anchor.get("kind"), anchor.get("value"), anchor.get("seq"))
            if key in seen:
                continue
            seen.add(key)
            merged.append(anchor)
    return merged


def _artifact_anchors_row(artifact: Any) -> list[dict[str, Any]]:
    if artifact is None:
        return []
    try:
        raw = artifact["anchors_json"] if "anchors_json" in artifact.keys() else "[]"
        value = json.loads(raw or "[]")
    except Exception:
        value = []
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _artifact_source_refs_row(artifact: Any) -> list[dict[str, Any]]:
    if artifact is None:
        return []
    try:
        value = json.loads(artifact["source_refs_json"] or "[]")
    except Exception:
        value = []
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _quote_from_payload(payload: dict[str, Any]) -> str:
    text = re.sub(r"\s+", " ", str(payload.get("text") or "").strip())
    if text:
        return text[:80]
    names = [str(att.get("name") or "").strip() for att in payload.get("attachments") or []]
    names = [name for name in names if name]
    return ("[附件] " + "、".join(names))[:80] if names else ""


def _build_source_refs(
    conn: Any,
    session_id: str,
    sources: list[int],
    payloads_by_seq: dict[int, dict[str, Any]],
    prev_refs_by_seq: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    for seq in sources:
        ref: dict[str, Any] | None = None
        payload = payloads_by_seq.get(seq)
        if payload is not None:
            ref = {
                "type": "message",
                "seq": seq,
                "quote": _quote_from_payload(payload),
                "time": payload.get("time") or "",
            }
        elif seq in prev_refs_by_seq:
            previous = prev_refs_by_seq[seq]
            ref = {
                "type": "message",
                "seq": seq,
                "quote": str(previous.get("quote") or ""),
                "time": str(previous.get("time") or ""),
            }
        else:
            row = conn.execute(
                "SELECT * FROM message WHERE capture_session_id = ? AND seq = ?",
                (session_id, seq),
            ).fetchone()
            if row is not None:
                labels_map = _labels_by_message(conn, [row["id"]])
                ref = {
                    "type": "message",
                    "seq": seq,
                    "quote": _quote_from_payload(_message_payload(conn, row, labels_map)),
                    "time": format_ts(row["created_at"]),
                }
        if ref is not None:
            refs.append(ref)
    return refs


def _segment_view(node: dict[str, Any]) -> dict[str, Any]:
    return {
        "level": int(node.get("level") or 1),
        "from_seq": node.get("from_seq"),
        "to_seq": node.get("to_seq"),
        "summary": node["summary"],
    }


def _seq_range(items: list[dict[str, Any]], fallback: int | None = None) -> tuple[int | None, int | None]:
    seqs = [int(item["seq"]) for item in items if isinstance(item.get("seq"), int)]
    if not seqs:
        return fallback, fallback
    return min(seqs), max(seqs)


async def _run_hierarchical(
    session_id: str,
    session_meta: dict[str, Any],
    payloads: list[dict[str, Any]],
    prev_content: dict[str, Any] | None,
    last_covered: int,
    valid_seqs: set[int],
    anchors: list[dict[str, Any]],
    total_messages: int,
    full_refresh: bool,
    settings: Any,
    direct_tokens: int,
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """map-reduce：消息 → 段摘要（level 1）→ 中间归并（level+1）→ 最终滚动草稿。"""
    segment_system = with_summary_preference(load_prompt("segment_system"))
    rollup_system = with_summary_preference(load_prompt("rollup_system"))
    map_overhead = estimate_tokens(segment_system) + estimate_tokens({"session": session_meta, "segment": {"from_seq": 1, "to_seq": 1, "ordinal": 1, "total": 1}, "messages": [], "anchors": []}) + 20
    message_groups = plan_message_groups(
        payloads,
        max_tokens=settings.summary_map_max_tokens,
        overhead_tokens=map_overhead,
    )
    events.publish("summary_progress", session_id=session_id, data={"stage": "segment", "done": 0, "total": len(message_groups)})

    leaf_nodes: list[dict[str, Any]] = []
    segments: list[dict[str, Any]] = []
    map_calls = 0
    for index, group in enumerate(message_groups):
        from_seq, to_seq = _seq_range(group)
        group_seqs = {int(item["seq"]) for item in group if isinstance(item.get("seq"), int)}
        segment_payload = {
            "session": session_meta,
            "segment": {"from_seq": from_seq, "to_seq": to_seq, "ordinal": index + 1, "total": len(message_groups)},
            "messages": group,
            "anchors": anchors[:40],
        }
        raw = await chat_json(
            "segment_summary",
            segment_system,
            segment_payload,
            tier="fast",
            prompt_version=SEGMENT_PROMPT_VERSION,
        )
        content = normalize_summary(raw)
        content["sources"] = [seq for seq in content["sources"] if seq in group_seqs]
        map_calls += 1
        leaf_nodes.append({"summary": content, "level": 1, "from_seq": from_seq, "to_seq": to_seq})
        segments.append({
            "level": 1,
            "ordinal": index,
            "from_seq": from_seq,
            "to_seq": to_seq,
            "content": content,
            "prompt_version": SEGMENT_PROMPT_VERSION,
            "tokens_in": estimate_payload_tokens(segment_system, segment_payload),
            "tokens_out": estimate_tokens(content),
        })
        events.publish(
            "summary_progress",
            session_id=session_id,
            data={"stage": "segment", "done": index + 1, "total": len(message_groups)},
        )

    nodes = leaf_nodes
    level = 1
    reduce_calls = 0
    fanout = max(2, int(settings.summary_reduce_fanout))
    reduce_overhead = estimate_tokens(rollup_system) + estimate_tokens({"session": session_meta, "prev_summary": prev_content or {}, "prev_covered_seq": 0, "segments": [{"level": 1, "from_seq": 1, "to_seq": 1, "summary": {}}], "total_messages": total_messages, "full_refresh": True, "anchors": anchors[:40], "partial": False}) + 40
    final_summary: dict[str, Any] | None = None
    while True:
        final_payload = {
            "session": session_meta,
            "prev_summary": prev_content,
            "prev_covered_seq": last_covered,
            "segments": [_segment_view(node) for node in nodes],
            "total_messages": total_messages,
            "full_refresh": bool(full_refresh),
            "anchors": anchors[:60],
            "partial": False,
        }
        fits = (
            len(nodes) <= fanout
            and estimate_payload_tokens(rollup_system, final_payload) <= settings.summary_reduce_max_tokens
        )
        if fits or len(nodes) <= 1 or level >= 5:
            raw = await chat_json(
                "rollup_summary",
                rollup_system,
                final_payload,
                tier="fast",
                prompt_version=ROLLUP_PROMPT_VERSION,
            )
            final_summary = normalize_summary(raw)
            reduce_calls += 1
            break
        # 分组归并：每组生成一份中间摘要（level+1）
        wrapped_groups = plan_summary_groups(
            nodes,
            max_tokens=settings.summary_reduce_max_tokens,
            overhead_tokens=reduce_overhead,
        )
        next_nodes: list[dict[str, Any]] = []
        for group_index, wrapped_group in enumerate(wrapped_groups):
            group_nodes = [item["summary"] for item in wrapped_group]
            partial_payload = {
                "session": session_meta,
                "prev_summary": None,
                "prev_covered_seq": 0,
                "segments": [_segment_view(node) for node in group_nodes],
                "total_messages": total_messages,
                "full_refresh": False,
                "anchors": anchors[:60],
                "partial": True,
            }
            raw = await chat_json(
                "rollup_summary",
                rollup_system,
                partial_payload,
                tier="fast",
                prompt_version=ROLLUP_PROMPT_VERSION,
            )
            merged = normalize_summary(raw)
            merged["sources"] = [seq for seq in merged["sources"] if seq in valid_seqs]
            reduce_calls += 1
            from_seq = min((node.get("from_seq") for node in group_nodes if isinstance(node.get("from_seq"), int)), default=None)
            to_seq = max((node.get("to_seq") for node in group_nodes if isinstance(node.get("to_seq"), int)), default=None)
            next_nodes.append({"summary": merged, "level": level + 1, "from_seq": from_seq, "to_seq": to_seq})
            segments.append({
                "level": level + 1,
                "ordinal": group_index,
                "from_seq": from_seq,
                "to_seq": to_seq,
                "content": merged,
                "prompt_version": ROLLUP_PROMPT_VERSION,
                "tokens_in": estimate_payload_tokens(rollup_system, partial_payload),
                "tokens_out": estimate_tokens(merged),
            })
            events.publish(
                "summary_progress",
                session_id=session_id,
                data={"stage": "reduce", "level": level + 1, "done": group_index + 1, "total": len(wrapped_groups)},
            )
        nodes = next_nodes
        level += 1

    assert final_summary is not None
    final_summary["sources"] = [seq for seq in final_summary["sources"] if seq in valid_seqs]
    meta = {
        "mode": "hierarchical",
        "reason": "over_budget",
        "direct_estimated_tokens": direct_tokens,
        "direct_max_tokens": settings.summary_direct_max_tokens,
        "map_max_tokens": settings.summary_map_max_tokens,
        "reduce_max_tokens": settings.summary_reduce_max_tokens,
        "reduce_fanout": fanout,
        "leaf_segments": len(leaf_nodes),
        "segments": len(segments),
        "map_calls": map_calls,
        "reduce_calls": reduce_calls,
        "levels": level,
        "anchor_count": len(anchors),
        "prompt_versions": {
            "segment": SEGMENT_PROMPT_VERSION,
            "rollup": ROLLUP_PROMPT_VERSION,
        },
    }
    return final_summary, meta, segments


async def run_rolling_summary(session_id: str, refresh_all: bool = False) -> str | None:
    """滚动总结：小批次直连滚动；超 token 预算自动分层 map-reduce。refresh_all=True 从头重算。"""
    settings = get_settings()
    with read_conn() as conn:
        session = _load_session(conn, session_id)
        if session is None or session["status"] != "active":
            return None
        if int(session["head_seq"] or 0) < settings.min_summary_records:
            return None
        if refresh_all:
            rows = conn.execute(
                "SELECT * FROM message WHERE capture_session_id = ? AND seq IS NOT NULL ORDER BY seq ASC",
                (session_id,),
            ).fetchall()
            last_covered = 0
            prev = None
        else:
            last_covered = int(session["last_covered_seq"] or 0)
            rows = conn.execute(
                "SELECT * FROM message WHERE capture_session_id = ? AND seq > ? ORDER BY seq ASC",
                (session_id, last_covered),
            ).fetchall()
            prev = _artifact_by_id(conn, session["head_artifact_id"])
        if not rows:
            return None
        payloads = _load_message_payloads(conn, rows)
        valid_seqs = _valid_seqs(conn, session_id)
        new_anchors = _collect_anchors(payloads)
        previous_anchors = _artifact_anchors_row(prev)
        anchors = _merge_anchors(previous_anchors, new_anchors)
        prev_content = None
        if prev is not None:
            try:
                parsed = json.loads(prev["content_json"] or "{}")
                prev_content = parsed if isinstance(parsed, dict) else None
            except Exception:
                prev_content = None
        prev_refs = {int(ref.get("seq")): ref for ref in _artifact_source_refs_row(prev) if isinstance(ref.get("seq"), int)}
        session_meta = {
            "title": session["title"],
            "context": session["context_text"] or None,
            "started_at": format_ts(session["started_at"]),
            "continued_from": session["continued_from"] if "continued_from" in session.keys() else "",
        }
        total_messages = int(session["head_seq"] or 0)
        payloads_by_seq: dict[int, dict[str, Any]] = {}
        for item in payloads:
            if isinstance(item.get("seq"), int):
                payloads_by_seq.setdefault(int(item["seq"]), item)
        covered_from = int(rows[0]["seq"])
        if prev is not None and prev["covered_from_seq"] is not None:
            covered_from = min(covered_from, int(prev["covered_from_seq"]))
        covered_to = int(rows[-1]["seq"])
        base_meta = {
            "map_max_tokens": settings.summary_map_max_tokens,
            "reduce_max_tokens": settings.summary_reduce_max_tokens,
            "direct_max_tokens": settings.summary_direct_max_tokens,
            "anchor_count": len(anchors),
        }

    direct_system = with_summary_preference(load_prompt("rolling_system"))
    direct_payload = {
        "session": session_meta,
        "prev_summary": prev_content,
        "prev_covered_seq": last_covered,
        "new_messages": payloads,
        "total_messages": total_messages,
        "full_refresh": bool(refresh_all),
        "anchors": anchors[:60],
    }
    direct_tokens = estimate_payload_tokens(direct_system, direct_payload)
    used_prompt_version = ROLLING_PROMPT_VERSION
    segments: list[dict[str, Any]] = []
    if direct_tokens <= settings.summary_direct_max_tokens:
        raw = await chat_json(
            "rolling_summary",
            direct_system,
            direct_payload,
            tier="fast",
            prompt_version=ROLLING_PROMPT_VERSION,
        )
        content = normalize_summary(raw)
        meta = {**base_meta, "mode": "direct", "estimated_tokens": direct_tokens, "reason": "within_budget", "prompt_versions": {"rolling": ROLLING_PROMPT_VERSION}}
    else:
        content, meta, segments = await _run_hierarchical(
            session_id,
            session_meta,
            payloads,
            prev_content,
            last_covered,
            valid_seqs,
            anchors,
            total_messages,
            bool(refresh_all),
            settings,
            direct_tokens,
        )
        used_prompt_version = ROLLUP_PROMPT_VERSION
        meta["prompt_versions"] = {"rolling": ROLLING_PROMPT_VERSION, "rollup": ROLLUP_PROMPT_VERSION, "segment": SEGMENT_PROMPT_VERSION}

    content["sources"] = [seq for seq in content["sources"] if seq in valid_seqs]
    anchor_count = len(anchors)
    meta["anchor_count"] = anchor_count

    with write_tx() as conn:
        source_refs = _build_source_refs(conn, session_id, content["sources"], payloads_by_seq, prev_refs)
        current = _load_session(conn, session_id)
        if current is None or current["status"] != "active":
            return None
        version = int(current["draft_version"] or 0) + 1
        artifact_id = next_ulid()
        previous_id = current["head_artifact_id"]
        timestamp = now()
        conn.execute(
            "INSERT INTO summary_artifact (id, owner_id, scope, target_id, kind, version, status, parent_id, "
            "covered_from_seq, covered_to_seq, content_json, md, source_refs_json, anchors_json, meta_json, prompt_version, model, created_at) "
            "VALUES (?, ?, 'session', ?, 'rolling_draft', ?, 'ready', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                artifact_id, db.get_owner_id(), session_id, version, previous_id,
                covered_from, covered_to, json.dumps(content, ensure_ascii=False),
                render_markdown(current["title"], content, dict(current), version=version),
                json.dumps(source_refs, ensure_ascii=False),
                json.dumps(anchors, ensure_ascii=False),
                json.dumps(meta, ensure_ascii=False),
                used_prompt_version, model_for("fast"), timestamp,
            ),
        )
        for segment in segments:
            conn.execute(
                "INSERT INTO summary_segment (id, owner_id, session_id, artifact_id, level, ordinal, from_seq, to_seq, "
                "content_json, md, model, prompt_version, tokens_in, tokens_out, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?)",
                (
                    next_ulid(), db.get_owner_id(), session_id, artifact_id,
                    int(segment.get("level") or 1), int(segment.get("ordinal") or 0),
                    segment.get("from_seq"), segment.get("to_seq"),
                    json.dumps(segment.get("content") or {}, ensure_ascii=False),
                    model_for("fast"), segment.get("prompt_version"),
                    segment.get("tokens_in"), segment.get("tokens_out"), timestamp,
                ),
            )
        if previous_id:
            conn.execute(
                "UPDATE summary_artifact SET status = 'superseded', superseded_by = ? "
                "WHERE id = ? AND status = 'ready'",
                (artifact_id, previous_id),
            )
        conn.execute(
            "UPDATE capture_session SET last_covered_seq = ?, draft_version = ?, head_artifact_id = ?, "
            "updated_at = ? WHERE id = ?",
            (covered_to, version, artifact_id, timestamp, session_id),
        )
        minutes = conn.execute(
            "SELECT id FROM minutes WHERE session_id = ?", (session_id,)
        ).fetchone()
        if minutes:
            conn.execute(
                "UPDATE minutes SET status = 'rolling', head_artifact_id = ?, version = ?, updated_at = ? "
                "WHERE session_id = ?",
                (artifact_id, version, timestamp, session_id),
            )
        else:
            minutes_id = next_ulid()
            conn.execute(
                "INSERT INTO minutes (id, owner_id, session_id, status, head_artifact_id, version, title, "
                "created_at, updated_at) VALUES (?, ?, ?, 'rolling', ?, ?, ?, ?, ?)",
                (minutes_id, db.get_owner_id(), session_id, artifact_id, version, current["title"], timestamp, timestamp),
            )
            conn.execute(
                "UPDATE capture_session SET minutes_id = ? WHERE id = ?", (minutes_id, session_id)
            )
    return artifact_id


def checkpoint_row_to_dict(row: Any) -> dict[str, Any]:
    try:
        content = json.loads(row["content_json"] or "{}")
    except Exception:
        content = {}
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "covered_to_seq": int(row["covered_to_seq"] or 0),
        "content": content if isinstance(content, dict) else {},
        "md": row["md"] or "",
        "model": row["model"],
        "prompt_version": row["prompt_version"],
        "created_at": row["created_at"],
    }


def get_latest_checkpoint(session_id: str) -> dict[str, Any] | None:
    with read_conn() as conn:
        row = conn.execute(
            "SELECT * FROM session_checkpoint WHERE session_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (session_id,),
        ).fetchone()
    return checkpoint_row_to_dict(row) if row is not None else None


def build_fallback_checkpoint(session_row: Any, summary_content: dict[str, Any], anchors: list[dict[str, Any]]) -> dict[str, Any]:
    """模型不可用时，用最新总结确定性拼一份续接要点（不产生额外 LLM 调用）。"""
    session = dict(session_row) if not isinstance(session_row, dict) else session_row
    goal = (session.get("context_text") or session.get("title") or "继续记录").strip()[:200]
    decisions = _as_str_list(summary_content.get("decisions"))
    actions = _as_action_items(summary_content.get("action_items"))
    in_progress = [str(item["task"]) for item in actions if item.get("task")]
    questions = _as_str_list(summary_content.get("open_questions"))
    critical: list[str] = []
    for anchor in anchors or []:
        kind = anchor.get("kind")
        value = str(anchor.get("value") or "").strip()
        if not value or kind in ("message", "label"):
            continue
        piece = value if kind == "url" else f"{kind}: {value}"
        if piece not in critical:
            critical.append(piece)
    return {
        "goal": goal,
        "constraints": [],
        "progress": {"done": decisions, "in_progress": in_progress, "blocked": questions},
        "key_decisions": decisions,
        "next_steps": in_progress,
        "open_questions": questions,
        "critical_context": critical[:10],
        "sources": [seq for seq in summary_content.get("sources") or [] if isinstance(seq, int)],
    }


async def ensure_checkpoint(session_id: str, force: bool = False) -> dict[str, Any]:
    """生成/复用当前会话的续接要点；LLM 失败会抛出 LLMError，调用方可回退到 build_fallback_checkpoint。"""
    with read_conn() as conn:
        session = _load_session(conn, session_id)
        if session is None:
            raise CheckpointError("纪要不存在")
        artifact = _artifact_by_id(conn, session["head_artifact_id"]) if session["head_artifact_id"] else None
        if artifact is None:
            artifact = conn.execute(
                "SELECT * FROM summary_artifact WHERE scope = 'session' AND target_id = ? ORDER BY version DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        if artifact is None:
            raise CheckpointError("该纪要还没有可继承的总结")
        latest = conn.execute(
            "SELECT * FROM session_checkpoint WHERE session_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        head_seq = int(session["head_seq"] or 0)
        if not force and latest is not None:
            if (
                int(latest["covered_to_seq"] or 0) >= head_seq
                and latest["prompt_version"] == CHECKPOINT_PROMPT_VERSION
                and int(latest["created_at"] or 0) >= int(artifact["created_at"] or 0)
            ):
                return {**checkpoint_row_to_dict(latest), "cached": True}
        try:
            summary_content = json.loads(artifact["content_json"] or "{}")
        except Exception:
            summary_content = {}
        rows = conn.execute(
            "SELECT * FROM message WHERE capture_session_id = ? AND seq IS NOT NULL ORDER BY seq ASC",
            (session_id,),
        ).fetchall()
        payloads = _load_message_payloads(conn, rows)
        valid_seqs = {int(row["seq"]) for row in rows}
        anchors = _artifact_anchors_row(artifact) or _collect_anchors(payloads)
        recent_payloads = payloads[-5:]
        recent = [
            {
                "seq": item.get("seq"),
                "time": item.get("time"),
                "text": str(item.get("text") or "")[:800],
                "labels": item.get("labels") or [],
                "source_url": item.get("source_url") or "",
                "attachments": [att.get("name") for att in item.get("attachments") or []],
            }
            for item in recent_payloads
        ]
        session_meta = {
            "title": session["title"],
            "context": session["context_text"] or None,
            "started_at": format_ts(session["started_at"]),
            "status": session["status"],
        }
        payload = {
            "session": session_meta,
            "summary": summary_content,
            "recent_messages": recent,
            "anchors": anchors[:60],
            "total_messages": head_seq,
        }
    system = with_summary_preference(load_prompt("checkpoint_system"))
    raw = await chat_json(
        "session_checkpoint",
        system,
        payload,
        tier="fast",
        prompt_version=CHECKPOINT_PROMPT_VERSION,
    )
    content = normalize_checkpoint(raw)
    content["sources"] = [seq for seq in content["sources"] if seq in valid_seqs]
    md = render_checkpoint_markdown(content)
    row_id = next_ulid()
    timestamp = now()
    with write_tx() as conn:
        conn.execute(
            "INSERT INTO session_checkpoint (id, owner_id, session_id, covered_to_seq, content_json, md, model, prompt_version, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                row_id, db.get_owner_id(), session_id, head_seq,
                json.dumps(content, ensure_ascii=False), md,
                model_for("fast"), CHECKPOINT_PROMPT_VERSION, timestamp,
            ),
        )
        row = conn.execute("SELECT * FROM session_checkpoint WHERE id = ?", (row_id,)).fetchone()
    return {**checkpoint_row_to_dict(row), "cached": False}
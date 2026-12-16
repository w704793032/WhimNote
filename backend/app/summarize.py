import json
import time
from typing import Any

from . import db
from .config import get_settings
from .db import next_ulid, now, read_conn, write_tx
from .llm import LLMError, chat_json, model_for

ROLLING_PROMPT_VERSION = "rolling-v2"

_ROLLING_SYSTEM = """你是 WhimNote 的个人会议纪要助手，为单人用户整理一场进行中的记录。
只根据用户提供的消息与附件文本总结，不得引入外部知识，不要编造人名、数字、日期和事实。
只输出一个 JSON 对象（不要 Markdown、代码围栏或解释），结构如下：
{
  "overview": "2-3 句话概括当前讨论状态",
  "topics": [{"title": "议题", "points": ["要点"]}],
  "decisions": ["已达成的决议"],
  "action_items": [{"task": "待办事项", "owner": "负责人或 null", "due": "截止时间或 null"}],
  "open_questions": ["待确认的问题"],
  "sources": [所依据消息的 seq 数字]
}
规则：
1. 上一版总结只用于保持结构与连续性；新增消息是补充就并入，是更正就修正，无法判断就单列。
2. 没有决议/待办/问题时对应字段给空数组 []。
3. 不要出现输入之外的人名或数字；不确定的放在 open_questions。
4. sources 只填输入消息中真实存在的 seq。
5. 如果 session.context 提供了背景/主题，请围绕它组织和取舍总结内容（优先相关议题、风险与待办）；但背景只是引导，不得当作已经发生的会议事实。
6. attachments 中 role=source 的图片，其 vision_text 是视觉分析结果，可作为内容依据；role=illustration 的图片只用于纪要插图，不要从图片推断会议事实。"""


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
            text = _as_text(value.get("text") or value.get("decision") or value.get("question"))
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
        raise LLMError("总结结果不是 JSON 对象")
    return {
        "overview": _as_text(raw.get("overview")) or "（模型未返回概述）",
        "topics": _as_topics(raw.get("topics")),
        "decisions": _as_str_list(raw.get("decisions")),
        "action_items": _as_action_items(raw.get("action_items")),
        "open_questions": _as_str_list(raw.get("open_questions")),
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


def _attachment_rows(conn: Any, message_id: str) -> list[Any]:
    return conn.execute(
        "SELECT a.*, ma.usage_mode AS ma_usage_mode, ma.resolved_role AS ma_resolved_role "
        "FROM message_attachment ma JOIN attachment a ON a.id = ma.attachment_id "
        "WHERE ma.message_id = ? ORDER BY ma.ordinal",
        (message_id,),
    ).fetchall()


def _message_payload(conn: Any, row: Any) -> dict[str, Any]:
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
    return {
        "seq": row["seq"],
        "time": format_ts(row["created_at"]),
        "text": row["text"],
        "attachments": attachments,
    }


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


async def run_rolling_summary(session_id: str, refresh_all: bool = False) -> str | None:
    """滚动总结：增量消费新消息；refresh_all=True 时基于全部消息重新总结一份。"""
    with read_conn() as conn:
        session = _load_session(conn, session_id)
        if session is None or session["status"] != "active":
            return None
        if int(session["head_seq"] or 0) < get_settings().min_summary_records:
            return None
        if refresh_all:
            # 用户主动“重新总结”：忽略增量游标，用全部消息从头生成新版本，不继承旧总结。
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
        payload = {
            "session": {
                "title": session["title"],
                "context": session["context_text"] or None,
                "started_at": format_ts(session["started_at"]),
            },
            "prev_summary": json.loads(prev["content_json"]) if prev else None,
            "prev_covered_seq": last_covered,
            "new_messages": [_message_payload(conn, row) for row in rows],
            "total_messages": int(session["head_seq"] or 0),
            "full_refresh": bool(refresh_all),
        }
        valid_seqs = _valid_seqs(conn, session_id)

    raw = await chat_json("rolling_summary", _ROLLING_SYSTEM, payload, tier="fast")
    content = normalize_summary(raw)
    sources = [seq for seq in content["sources"] if seq in valid_seqs]
    content["sources"] = sources
    covered_from = int(rows[0]["seq"])
    covered_to = int(rows[-1]["seq"])

    with write_tx() as conn:
        current = _load_session(conn, session_id)
        if current is None or current["status"] != "active":
            return None
        version = int(current["draft_version"] or 0) + 1
        artifact_id = next_ulid()
        source_refs = json.dumps(
            [{"type": "message", "seq": seq} for seq in sources],
            ensure_ascii=False,
        )
        previous_id = current["head_artifact_id"]
        conn.execute(
            "INSERT INTO summary_artifact (id, owner_id, scope, target_id, kind, version, status, parent_id, "
            "covered_from_seq, covered_to_seq, content_json, md, source_refs_json, prompt_version, model, created_at) "
            "VALUES (?, ?, 'session', ?, 'rolling_draft', ?, 'ready', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                artifact_id, db.get_owner_id(), session_id, version, previous_id,
                covered_from, covered_to, json.dumps(content, ensure_ascii=False),
                render_markdown(current["title"], content, dict(current), version=version),
                source_refs, ROLLING_PROMPT_VERSION, model_for("fast"), now(),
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
            (covered_to, version, artifact_id, now(), session_id),
        )
        minutes = conn.execute(
            "SELECT id FROM minutes WHERE session_id = ?", (session_id,)
        ).fetchone()
        if minutes:
            conn.execute(
                "UPDATE minutes SET status = 'rolling', head_artifact_id = ?, version = ?, updated_at = ? "
                "WHERE session_id = ?",
                (artifact_id, version, now(), session_id),
            )
        else:
            minutes_id = next_ulid()
            conn.execute(
                "INSERT INTO minutes (id, owner_id, session_id, status, head_artifact_id, version, title, "
                "created_at, updated_at) VALUES (?, ?, ?, 'rolling', ?, ?, ?, ?, ?)",
                (minutes_id, db.get_owner_id(), session_id, artifact_id, version, current["title"], now(), now()),
            )
            conn.execute(
                "UPDATE capture_session SET minutes_id = ? WHERE id = ?", (minutes_id, session_id)
            )
    return artifact_id

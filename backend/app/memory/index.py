"""统一检索索引：search_doc 物化表 + FTS5 trigram 手动同步 + LIKE fallback。

- 唯一索引实现（回忆页、助理工具、行程资料共用），不按域各建搜索。
- search_doc 是派生数据，可随时通过 rebuild_all() 全量重建。
- FTS5 trigram 仅能匹配 >=3 字符；<3 字符或 FTS 无结果时回退 search_doc LIKE。
- search_fts 的文本为 title + text（让标题也可检索），search_doc.text 保留正文原文。
"""
from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
import time
from typing import Any

from .. import timeutil
from ..db import get_owner_id, now, read_conn, write_tx

logger = logging.getLogger("whimnote.memory.index")

DOC_TYPES = ("message", "summary", "memory", "agent", "trip")
TYPE_WEIGHT = {"memory": 1.25, "summary": 1.1, "message": 1.0, "agent": 0.95, "trip": 0.9}
DEFAULT_LIMIT = 10
MAX_LIMIT = 100

# 自然语言问句松弛召回用：疑问/功能短语与功能字（只用于从问句中抽取关键词 n-gram）。
_RELAXED_STOP_PHRASES = frozenset(
    {
        "什么", "怎么", "怎样", "怎么样", "为什么", "为何", "如何", "哪些", "哪个", "哪里", "哪儿",
        "谁", "什么时候", "时候", "多少", "多久", "几点", "几个", "是否", "有没有", "是不是",
        "能不能", "会不会", "可不可以", "可以", "来着", "上次", "之前", "以前", "刚才", "请问",
        "告诉", "记得", "说过", "到底", "究竟", "帮我", "帮忙", "一下", "关于", "对于", "的话",
        "我们", "你们", "他们", "她们", "这个", "那个", "这些", "那些", "然后", "但是", "因为",
        "所以", "如果", "那么", "啥", "咋", "咋样", "啥时候", "哪天", "哪年", "几号", "几月",
        "几次", "哪位", "做什么", "干什么", "干嘛", "行不行", "好不好", "对不对", "吗", "呢", "吧",
        "啊", "呀", "嘛", "哦", "的", "了", "是", "哪", "几", "请",
    }
)
_RELAXED_FUNCTION_CHARS = frozenset("的了吗呢吧啊呀嘛哦是在有和与及就也还都很太不没要会能给把被这那些哪谁几多少对为以于之其而但或")
_ENGLISH_STOP_WORDS = frozenset(
    {
        "the", "and", "for", "are", "was", "were", "did", "does", "what", "when", "where", "which",
        "who", "whom", "whose", "why", "how", "is", "am", "to", "of", "in", "on", "at", "by", "my",
        "your", "his", "her", "its", "our", "their", "me", "you", "he", "she", "it", "we", "they",
        "this", "that", "these", "those", "do", "have", "has", "had", "about", "from", "with",
        "can", "could", "would", "should", "will", "shall", "a", "an", "i",
    }
)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).replace("\x00", "").strip()


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _load_refs(value: Any) -> list[dict[str, Any]]:
    if not value:
        return []
    if isinstance(value, list):
        return [dict(item) for item in value if isinstance(item, dict)]
    try:
        parsed = json.loads(value)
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
    return [dict(item) for item in value if isinstance(item, dict)]


def _load_json(value: Any, default: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _created_ts(value: Any) -> int:
    if value is None or value == "":
        return now()
    try:
        ts = timeutil.to_epoch(value)
    except (ValueError, TypeError):
        ts = None
    return int(ts) if ts is not None else now()


def _normalize_types(types: Any) -> list[str] | None:
    if types is None:
        return None
    parts: list[str] = []
    if isinstance(types, str):
        raw = types.strip()
        if raw.lower() in ("", "all", "*"):
            return None
        parts = [p.strip().lower() for p in re.split(r"[,，\s]+", raw) if p.strip()]
    elif isinstance(types, (list, tuple, set)):
        for item in types:
            if item is None:
                continue
            parts.extend(p.strip().lower() for p in re.split(r"[,，\s]+", str(item)) if p.strip())
    else:
        raise ValueError("types 必须是数组或逗号分隔字符串")
    if not parts or "all" in parts:
        return None
    invalid = sorted({p for p in parts if p not in DOC_TYPES})
    if invalid:
        raise ValueError(f"不支持的检索类型：{', '.join(invalid)}")
    return list(dict.fromkeys(parts))


def _parse_bound(value: Any, *, end: bool = False) -> int | None:
    """date_from/date_to 可为 epoch 秒、ISO 时间或 YYYY-MM-DD（按本地日界解释）。"""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("日期不能是布尔值")
    if isinstance(value, (int, float)):
        return int(value)
    raw = str(value).strip()
    if not raw:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        start, next_start = timeutil.day_bounds(raw)
        return next_start - 1 if end else start
    try:
        ts = timeutil.to_epoch(raw)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"无法解析日期：{raw}") from exc
    return int(ts) if ts is not None else None


def _parse_terms(query: Any) -> list[str]:
    raw = str(query or "").strip()
    if not raw:
        return []
    terms = [t for t in re.split(r"\s+", raw) if t]
    return list(dict.fromkeys(terms))


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _default_ref(doc_type: str, doc_id: str, session_id: str | None, title: str, text: str) -> dict[str, Any]:
    quote = " ".join(text.split())[:80]
    if doc_type == "message":
        return {"type": "message", "id": doc_id, "session_id": session_id, "quote": quote}
    if doc_type == "summary":
        return {"type": "summary", "session_id": session_id, "quote": quote}
    if doc_type == "memory":
        return {"type": "memory", "id": doc_id, "quote": quote}
    if doc_type == "agent":
        return {"type": "agent_message", "id": doc_id, "quote": quote}
    if doc_type == "trip":
        return {"type": "trip", "id": doc_id, "title": title}
    return {"type": doc_type, "id": doc_id}


def _validate_doc_type(doc_type: Any) -> str:
    value = str(doc_type or "").strip()
    if value not in DOC_TYPES:
        raise ValueError(f"不支持的文档类型：{doc_type}")
    return value


# ---------------------------------------------------------------------------
# search_doc / search_fts 写入与删除（必须同事务内成对操作）
# ---------------------------------------------------------------------------

def _delete_doc(conn: sqlite3.Connection, doc_type: str, doc_id: str) -> None:
    old = conn.execute(
        "SELECT id FROM search_doc WHERE doc_type = ? AND doc_id = ?", (doc_type, doc_id)
    ).fetchone()
    if old is None:
        return
    conn.execute("DELETE FROM search_fts WHERE rowid = ?", (int(old["id"]),))
    conn.execute("DELETE FROM search_doc WHERE id = ?", (int(old["id"]),))


def _write_doc(
    conn: sqlite3.Connection,
    doc_type: str,
    doc_id: str,
    doc: dict[str, Any],
    *,
    source_refs_specified: bool = True,
) -> bool:
    """先删旧 fts 行与 doc 行，再插入；空文本删除旧行。返回是否写入了新行。"""
    _delete_doc(conn, doc_type, doc_id)
    text = _clean_text(doc.get("text"))
    if not text:
        return False
    title = _clean_text(doc.get("title"))
    session_id = doc.get("session_id")
    created_at = _created_ts(doc.get("created_at"))
    refs_value = doc.get("source_refs")
    if source_refs_specified and refs_value is not None:
        refs = _coerce_refs(refs_value)
    else:
        refs = [_default_ref(doc_type, doc_id, session_id, title, text)]
    cur = conn.execute(
        "INSERT INTO search_doc (doc_type, doc_id, session_id, title, text, created_at, source_refs_json, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (doc_type, doc_id, session_id, title, text, created_at, _dumps(refs), now()),
    )
    doc_pk = int(cur.lastrowid)
    fts_text = f"{title}\n{text}" if title else text
    conn.execute("INSERT INTO search_fts (rowid, text) VALUES (?, ?)", (doc_pk, fts_text))
    return True


def _sync_doc(doc_type: str, doc_id: str, doc: dict[str, Any] | None) -> None:
    with write_tx() as conn:
        if doc is None:
            _delete_doc(conn, doc_type, doc_id)
        else:
            _write_doc(conn, doc_type, doc_id, doc)


def upsert_doc(
    doc_type: str,
    doc_id: str,
    title: str,
    text: str,
    *,
    session_id: str | None = None,
    created_at: Any = None,
    source_refs: Any = None,
) -> None:
    """幂等 upsert 一条检索文档；text 为空（含仅空白）时删除旧文档。"""
    doc_type = _validate_doc_type(doc_type)
    doc_id_s = str(doc_id if doc_id is not None else "").strip()
    if not doc_id_s:
        raise ValueError("doc_id 不能为空")
    doc = {
        "title": title or "",
        "text": text or "",
        "session_id": session_id,
        "created_at": created_at,
        "source_refs": source_refs,
    }
    with write_tx() as conn:
        _write_doc(conn, doc_type, doc_id_s, doc, source_refs_specified=source_refs is not None)


# ---------------------------------------------------------------------------
# 各来源 doc 构造（rebuild_all 与增量 index_* 共用）
# ---------------------------------------------------------------------------

def _message_doc(row: Any) -> dict[str, Any] | None:
    parts: list[str] = []
    for key in ("text", "derived_text", "source_title"):
        value = _clean_text(row[key] if key in row.keys() else "")
        if value:
            parts.append(value)
    text = "\n\n".join(parts).strip()
    if not text:
        return None
    title = _clean_text(row["source_title"] or "") or _clean_text(row["session_title"] or "")
    if not title:
        first = next((line.strip() for line in (row["text"] or "").splitlines() if line.strip()), "")
        title = first[:30] if first else "记录"
    quote_src = _clean_text(row["text"] or "") or _clean_text(row["derived_text"] or "") or _clean_text(row["source_title"] or "")
    quote = " ".join(quote_src.split())[:80]
    ref: dict[str, Any] = {
        "type": "message",
        "id": row["id"],
        "session_id": row["capture_session_id"],
        "seq": row["seq"],
        "quote": quote,
    }
    return {
        "title": title,
        "text": text,
        "session_id": row["capture_session_id"],
        "created_at": row["created_at"],
        "source_refs": [ref],
    }


def index_message(message_id: str) -> None:
    """增量索引单条消息（仅 ready；空文本 / 非 ready 删除旧文档）。"""
    mid = str(message_id or "").strip()
    if not mid:
        return None
    doc: dict[str, Any] | None = None
    with read_conn() as conn:
        row = conn.execute(
            "SELECT m.*, s.title AS session_title FROM message m "
            "LEFT JOIN capture_session s ON s.id = m.capture_session_id WHERE m.id = ?",
            (mid,),
        ).fetchone()
        if row is not None and row["status"] == "ready" and row["owner_id"] == get_owner_id():
            doc = _message_doc(row)
    _sync_doc("message", mid, doc)
    return None


def _agent_doc(row: Any) -> dict[str, Any] | None:
    if row["role"] != "user":
        return None
    content = _clean_text(row["content_md"] or "")
    if not content:
        return None
    title = _clean_text(row["thread_title"] or "") if "thread_title" in row.keys() else ""
    title = title or "助理对话"
    quote = " ".join(content.split())[:80]
    ref: dict[str, Any] = {
        "type": "agent_message",
        "id": row["id"],
        "thread_id": row["thread_id"],
        "quote": quote,
    }
    return {
        "title": title,
        "text": content,
        "session_id": row["thread_id"],
        "created_at": row["created_at"],
        "source_refs": [ref],
    }


def index_agent_message(message_id: str) -> None:
    """增量索引助理线程里的用户消息（assistant 消息不进入回忆索引）。"""
    mid = str(message_id or "").strip()
    if not mid:
        return None
    doc: dict[str, Any] | None = None
    with read_conn() as conn:
        row = conn.execute(
            "SELECT m.*, t.title AS thread_title FROM agent_message m "
            "JOIN agent_thread t ON t.id = m.thread_id WHERE m.id = ?",
            (mid,),
        ).fetchone()
        if row is not None and row["role"] == "user" and row["owner_id"] == get_owner_id():
            doc = _agent_doc(row)
    _sync_doc("agent", mid, doc)
    return None


def _memory_doc(row: Any) -> dict[str, Any] | None:
    if row["status"] != "active":
        return None
    content = _clean_text(row["content"] or "")
    if not content:
        return None
    subject = _clean_text(row["subject"] or "")
    # subject 与 content 直接拼接（如「妈妈」+「喜欢兰花」→「妈妈喜欢兰花」），
    # 便于中文 FTS 与跨边界关键词（「妈妈喜欢」）在同一子串上命中。
    text = f"{subject}{content}" if subject and not content.startswith(subject) else content
    title = f"记忆 · {subject}" if subject else "记忆"
    return {
        "title": title,
        "text": text,
        "session_id": None,
        "created_at": row["created_at"],
        "source_refs": _load_refs(row["source_refs_json"]),
    }


def index_memory(memory_id: str) -> None:
    """增量索引单条 active memory；superseded/deleted/不存在则从索引移除。"""
    mid = str(memory_id or "").strip()
    if not mid:
        return None
    doc: dict[str, Any] | None = None
    with read_conn() as conn:
        row = conn.execute(
            "SELECT * FROM memory_item WHERE id = ? AND owner_id = ?", (mid, get_owner_id())
        ).fetchone()
        if row is not None:
            doc = _memory_doc(row)
    _sync_doc("memory", mid, doc)
    return None


def _latest_summary(conn: sqlite3.Connection, session_id: str) -> tuple[Any | None, Any | None]:
    session = conn.execute(
        "SELECT * FROM capture_session WHERE id = ? AND owner_id = ?", (session_id, get_owner_id())
    ).fetchone()
    if session is None:
        return None, None
    candidate_ids: list[str] = []
    minutes = conn.execute(
        "SELECT head_artifact_id FROM minutes WHERE session_id = ?", (session_id,)
    ).fetchone()
    if minutes is not None and minutes["head_artifact_id"]:
        candidate_ids.append(minutes["head_artifact_id"])
    if session["head_artifact_id"]:
        candidate_ids.append(session["head_artifact_id"])
    for artifact_id in candidate_ids:
        artifact = conn.execute(
            "SELECT * FROM summary_artifact WHERE id = ? AND scope = 'session' AND target_id = ?",
            (artifact_id, session_id),
        ).fetchone()
        if artifact is not None and artifact["status"] != "failed":
            return session, artifact
    artifact = conn.execute(
        "SELECT * FROM summary_artifact WHERE scope = 'session' AND target_id = ? AND status != 'failed' "
        "ORDER BY created_at DESC, version DESC, rowid DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    return session, artifact


def _summary_structured_text(content: Any) -> str:
    if not isinstance(content, dict):
        return ""
    lines: list[str] = []
    overview = _clean_text(content.get("overview"))
    if overview:
        lines.append(overview)
    topics = content.get("topics") or []
    if isinstance(topics, list):
        for topic in topics:
            if not isinstance(topic, dict):
                continue
            topic_title = _clean_text(topic.get("title"))
            if topic_title:
                lines.append(f"## {topic_title}")
            points = topic.get("points") or []
            if isinstance(points, list):
                for point in points:
                    point_text = _clean_text(point)
                    if point_text:
                        lines.append(f"- {point_text}")
    for key, label in (("decisions", "决议"), ("open_questions", "待确认")):
        items = content.get(key) or []
        if isinstance(items, list):
            for item in items:
                item_text = _clean_text(item)
                if item_text:
                    lines.append(f"{label}：{item_text}")
    actions = content.get("action_items") or []
    if isinstance(actions, list):
        for action in actions:
            if isinstance(action, dict):
                task = _clean_text(action.get("task"))
                if not task:
                    continue
                bits: list[str] = []
                if action.get("owner"):
                    bits.append(f"负责人：{action.get('owner')}")
                if action.get("due"):
                    bits.append(f"截止：{action.get('due')}")
                suffix = f"（{'；'.join(bits)}）" if bits else ""
                lines.append(f"待办：{task}{suffix}")
            else:
                action_text = _clean_text(action)
                if action_text:
                    lines.append(f"待办：{action_text}")
    return "\n".join(lines).strip()


def _summary_doc(conn: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    session, artifact = _latest_summary(conn, session_id)
    if session is None or artifact is None:
        return None
    text = _clean_text(artifact["md"] or "")
    if not text:
        content = _load_json(artifact["content_json"], {})
        text = _summary_structured_text(content)
    if not text:
        return None
    title = _clean_text(session["title"] or "") or "纪要"
    quote = " ".join(text.split())[:80]
    ref: dict[str, Any] = {
        "type": "summary",
        "artifact_id": artifact["id"],
        "session_id": session_id,
        "quote": quote,
    }
    return {
        "title": title,
        "text": text,
        "session_id": session_id,
        "created_at": artifact["created_at"],
        "source_refs": [ref],
    }


def index_summary(session_id: str) -> None:
    """索引某场纪要的最新 summary（md 优先；空则结构化文字）；无 summary 则删除。"""
    sid = str(session_id or "").strip()
    if not sid:
        return None
    with read_conn() as conn:
        doc = _summary_doc(conn, sid)
    _sync_doc("summary", sid, doc)
    return None


_TRIP_BRIEF_LABELS = (
    ("destination", "目的地"),
    ("departure_city", "出发城市"),
    ("start_date", "开始日期"),
    ("days", "天数"),
    ("travelers", "同行人数"),
    ("budget", "预算"),
    ("preferences", "偏好"),
    ("constraints", "约束"),
    ("pace", "节奏"),
    ("max_walking_km", "每日步行上限(km)"),
    ("travel_mode", "交通方式"),
    ("day_windows", "每日可安排时段"),
    ("lodging_area", "住宿区域"),
    ("notes", "备注"),
    ("places", "候选地点"),
)


def _value_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, dict):
                name = next(
                    (str(item.get(k)).strip() for k in ("name", "place_name", "title", "label") if item.get(k)),
                    "",
                )
                if name:
                    rest = {
                        k: v
                        for k, v in item.items()
                        if k not in ("name", "place_name", "title", "label") and v not in (None, "", [], {})
                    }
                    label = name + (f"（{_dumps(rest)}）" if rest else "")
                    parts.append(label)
                else:
                    parts.append(_dumps(item))
            else:
                text_item = str(item).strip()
                if text_item:
                    parts.append(text_item)
        return "、".join(parts)
    if isinstance(value, dict):
        return _dumps(value)
    return str(value)


def _brief_text(brief: Any) -> str:
    if not isinstance(brief, dict):
        return _value_text(brief)
    lines: list[str] = []
    seen: set[str] = set()
    for key, label in _TRIP_BRIEF_LABELS:
        if key in brief and brief[key] not in (None, "", [], {}):
            lines.append(f"{label}：{_value_text(brief[key])}")
            seen.add(key)
    for key, value in brief.items():
        if key in seen or value in (None, "", [], {}):
            continue
        lines.append(f"{key}：{_value_text(value)}")
    return "\n".join(lines).strip()


def _itinerary_text(itinerary: Any) -> str:
    if not isinstance(itinerary, dict):
        return _value_text(itinerary)
    lines: list[str] = []
    for key, label in (
        ("origin", "出发地"),
        ("start_date", "开始日期"),
        ("days", "天数"),
        ("start_time", "每日开始时间"),
        ("end_time", "每日结束时间"),
        ("pace", "节奏"),
        ("travel_mode", "交通方式"),
        ("max_walking_km", "每日步行上限(km)"),
    ):
        value = itinerary.get(key)
        if value not in (None, "", [], {}):
            lines.append(f"{label}：{_value_text(value)}")
    for key, label in (("summary", "摘要"), ("overview", "概述"), ("notes", "备注")):
        value = _clean_text(itinerary.get(key))
        if value:
            lines.append(f"{label}：{value}")
    day_plans = itinerary.get("day_plans") or []
    if isinstance(day_plans, list):
        for day in day_plans:
            if not isinstance(day, dict):
                continue
            header = f"第{day.get('day', '?')}天"
            date_text = _clean_text(day.get("date"))
            if date_text:
                header += f" {date_text}"
            weather = _value_text(day.get("weather"))
            if weather:
                header += f" 天气：{weather}"
            lines.append(header)
            items = day.get("items") or []
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    place = _clean_text(item.get("place_name") or item.get("name") or item.get("title")) or "未命名地点"
                    start = _clean_text(item.get("start_time"))
                    end = _clean_text(item.get("end_time"))
                    span = f"{start}-{end} " if start or end else ""
                    line = f"- {span}{place}"
                    place_type = _clean_text(item.get("place_type"))
                    if place_type:
                        line += f"（{place_type}）"
                    note = _clean_text(item.get("note"))
                    if note:
                        line += f"：{note}"
                    lines.append(line)
            warnings = day.get("warnings") or []
            if isinstance(warnings, list):
                for warning in warnings:
                    warning_text = _clean_text(warning)
                    if warning_text:
                        lines.append(f"提示：{warning_text}")
    places = itinerary.get("places") or []
    if isinstance(places, list) and places and not day_plans:
        names: list[str] = []
        for place in places:
            if isinstance(place, dict):
                name = _clean_text(place.get("name") or place.get("place_name") or place.get("title"))
                if name:
                    names.append(name)
            elif place:
                names.append(_clean_text(place))
        if names:
            lines.append("候选地点：" + "、".join(names))
    return "\n".join(lines).strip()


def _trip_doc(conn: sqlite3.Connection, trip_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM trip WHERE id = ? AND owner_id = ?", (trip_id, get_owner_id())
    ).fetchone()
    if row is None:
        return None
    title = _clean_text(row["title"] or "") or (
        f"{_clean_text(row['destination'] or '')} 行程".strip() if row["destination"] else "行程"
    )
    lines: list[str] = [f"行程：{title}"]
    if _clean_text(row["destination"]):
        lines.append(f"目的地：{_clean_text(row['destination'])}")
    if _clean_text(row["departure_city"]):
        lines.append(f"出发城市：{_clean_text(row['departure_city'])}")
    if _clean_text(row["start_date"]):
        lines.append(f"开始日期：{_clean_text(row['start_date'])}")
    if row["days"]:
        lines.append(f"天数：{row['days']}")
    brief = _load_json(row["brief_json"], {})
    brief_text = _brief_text(brief)
    if brief_text:
        lines.append("【行程简报】\n" + brief_text)
    version = None
    if row["current_version_id"]:
        version = conn.execute(
            "SELECT * FROM trip_version WHERE id = ? AND trip_id = ?",
            (row["current_version_id"], trip_id),
        ).fetchone()
    if version is None:
        version = conn.execute(
            "SELECT * FROM trip_version WHERE trip_id = ? ORDER BY version DESC LIMIT 1", (trip_id,)
        ).fetchone()
    if version is not None:
        lines.append(f"【当前行程 v{version['version']}】")
        itinerary = _load_json(version["itinerary_json"], {})
        it_text = _itinerary_text(itinerary)
        if it_text:
            lines.append(it_text)
        reply_md = _clean_text(version["reply_md"] or "")
        if reply_md:
            lines.append("【行程说明】\n" + reply_md)
    text = "\n".join(lines).strip()
    if not text:
        return None
    self_ref: dict[str, Any] = {"type": "trip", "id": trip_id, "title": title}
    refs = [self_ref] + [
        ref
        for ref in _load_refs(row["source_refs_json"])
        if not (ref.get("type") == "trip" and str(ref.get("id") or "") == trip_id)
    ]
    return {
        "title": title,
        "text": text,
        "session_id": None,
        "created_at": row["created_at"],
        "source_refs": refs,
    }


def index_trip(trip_id: str) -> None:
    """索引单个行程的 brief 与当前版本 itinerary 摘要。"""
    tid = str(trip_id or "").strip()
    if not tid:
        return None
    with read_conn() as conn:
        doc = _trip_doc(conn, tid)
    _sync_doc("trip", tid, doc)
    return None


# ---------------------------------------------------------------------------
# 全量重建
# ---------------------------------------------------------------------------

def rebuild_all() -> int:
    """清空并重建统一索引：全部 ready 消息、每场最新 summary、active memory、agent 用户消息、trip。"""
    owner = get_owner_id()
    count = 0
    with write_tx() as conn:
        conn.execute("DELETE FROM search_fts")
        conn.execute("DELETE FROM search_doc")

        rows = conn.execute(
            "SELECT m.*, s.title AS session_title FROM message m "
            "LEFT JOIN capture_session s ON s.id = m.capture_session_id "
            "WHERE m.owner_id = ? AND m.status = 'ready' ORDER BY m.created_at ASC, m.id ASC",
            (owner,),
        ).fetchall()
        for row in rows:
            doc = _message_doc(row)
            if doc is not None and _write_doc(conn, "message", row["id"], doc):
                count += 1

        session_rows = conn.execute(
            "SELECT id FROM capture_session WHERE owner_id = ? ORDER BY created_at ASC, id ASC",
            (owner,),
        ).fetchall()
        for session_row in session_rows:
            session_id = session_row["id"]
            doc = _summary_doc(conn, session_id)
            if doc is not None and _write_doc(conn, "summary", session_id, doc):
                count += 1

        memory_rows = conn.execute(
            "SELECT * FROM memory_item WHERE owner_id = ? AND status = 'active' ORDER BY created_at ASC, id ASC",
            (owner,),
        ).fetchall()
        for row in memory_rows:
            doc = _memory_doc(row)
            if doc is not None and _write_doc(conn, "memory", row["id"], doc):
                count += 1

        agent_rows = conn.execute(
            "SELECT m.*, t.title AS thread_title FROM agent_message m "
            "JOIN agent_thread t ON t.id = m.thread_id "
            "WHERE m.owner_id = ? AND m.role = 'user' AND t.owner_id = ? "
            "ORDER BY m.created_at ASC, m.id ASC",
            (owner, owner),
        ).fetchall()
        for row in agent_rows:
            doc = _agent_doc(row)
            if doc is not None and _write_doc(conn, "agent", row["id"], doc):
                count += 1

        trip_rows = conn.execute(
            "SELECT id FROM trip WHERE owner_id = ? ORDER BY created_at ASC, id ASC", (owner,)
        ).fetchall()
        for row in trip_rows:
            doc = _trip_doc(conn, row["id"])
            if doc is not None and _write_doc(conn, "trip", row["id"], doc):
                count += 1
    return count


# ---------------------------------------------------------------------------
# 检索：FTS5 trigram 优先，<3 字符或 FTS 无结果回退 LIKE
# ---------------------------------------------------------------------------

def _filter_clauses(
    types: list[str] | None, from_ts: int | None, to_ts: int | None
) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if types:
        clauses.append("d.doc_type IN (" + ",".join("?" for _ in types) + ")")
        params.extend(types)
    if from_ts is not None:
        clauses.append("d.created_at >= ?")
        params.append(from_ts)
    if to_ts is not None:
        clauses.append("d.created_at <= ?")
        params.append(to_ts)
    return clauses, params


def _fts_query(fts_terms: list[str]) -> str:
    return " AND ".join('"' + term.replace('"', '""') + '"' for term in fts_terms)


def _passes_all_terms(row: Any, terms: list[str]) -> bool:
    haystack = ((row["title"] or "") + "\n" + (row["text"] or "")).casefold()
    return all(term.casefold() in haystack for term in terms)


def _run_fts(
    conn: sqlite3.Connection,
    fts_terms: list[str],
    types: list[str] | None,
    from_ts: int | None,
    to_ts: int | None,
    candidate_limit: int,
) -> list[Any]:
    clauses = ["search_fts MATCH ?"]
    params: list[Any] = [_fts_query(fts_terms)]
    extra, extra_params = _filter_clauses(types, from_ts, to_ts)
    clauses.extend(extra)
    params.extend(extra_params)
    sql = (
        "SELECT d.*, bm25(search_fts) AS fts_rank FROM search_fts "
        "JOIN search_doc AS d ON d.id = search_fts.rowid WHERE "
        + " AND ".join(clauses)
        + " ORDER BY fts_rank ASC, d.created_at DESC, d.id DESC LIMIT ?"
    )
    rows = conn.execute(sql, (*params, candidate_limit)).fetchall()
    return [row for row in rows if _passes_all_terms(row, fts_terms)]


def _run_like(
    conn: sqlite3.Connection,
    terms: list[str],
    types: list[str] | None,
    from_ts: int | None,
    to_ts: int | None,
    candidate_limit: int,
) -> list[Any]:
    clauses: list[str] = []
    params: list[Any] = []
    for term in terms:
        pattern = f"%{_escape_like(term)}%"
        clauses.append("(d.title LIKE ? ESCAPE '\\' OR d.text LIKE ? ESCAPE '\\')")
        params.extend([pattern, pattern])
    extra, extra_params = _filter_clauses(types, from_ts, to_ts)
    clauses.extend(extra)
    params.extend(extra_params)
    sql = (
        "SELECT d.* FROM search_doc AS d WHERE "
        + " AND ".join(clauses)
        + " ORDER BY d.created_at DESC, d.id DESC LIMIT ?"
    )
    return list(conn.execute(sql, (*params, candidate_limit)).fetchall())


def _is_relaxed_stop_gram(gram: str) -> bool:
    if gram in _RELAXED_STOP_PHRASES:
        return True
    for phrase in _RELAXED_STOP_PHRASES:
        if len(phrase) >= 2 and phrase in gram:
            return True
    if all(char in _RELAXED_FUNCTION_CHARS for char in gram):
        return True
    return False


def _relaxed_grams(query: Any) -> list[str]:
    """从自然语言问句抽取 2–4 字 n-gram（中文）或 >=3 字母词（英文），过滤疑问/停用词。"""
    text = re.sub(r"[_\W]+", " ", str(query or "").lower(), flags=re.UNICODE).strip()
    if not text:
        return []
    grams: list[str] = []
    for chunk in text.split():
        if re.search(r"[\u4e00-\u9fff]", chunk):
            compact = chunk.replace(" ", "")
            for size in (2, 3, 4):
                for start in range(0, len(compact) - size + 1):
                    gram = compact[start : start + size]
                    if _is_relaxed_stop_gram(gram):
                        continue
                    grams.append(gram)
        elif len(chunk) >= 3 and chunk not in _ENGLISH_STOP_WORDS:
            grams.append(chunk)
    return list(dict.fromkeys(grams))


# 仅自然语言问句才启用 n-gram 松弛召回；普通关键词/短句只走精确 FTS + LIKE 回退，
# 避免把「喜欢绛霄」这类精确短语误匹配到仅含「喜欢」「绛霄」的新文档。
_QUESTION_MARKERS = (
    "什么", "怎么", "哪", "谁", "吗", "呢", "多少", "几时", "多久", "多大",
    "为什么", "如何", "是否", "有没有", "能不能", "可不可以", "可不可以", "来着",
    "几点", "哪天", "哪里", "哪位", "哪个", "哪些", "是不是", "怎么样", "是否",
)


def _looks_like_question(query: Any) -> bool:
    text = str(query or "").strip()
    if not text:
        return False
    if "？" in text or "?" in text:
        return True
    return any(marker in text for marker in _QUESTION_MARKERS)

def _relaxed_search(
    conn: sqlite3.Connection,
    query: str,
    types: list[str] | None,
    from_ts: int | None,
    to_ts: int | None,
    limit: int,
) -> list[tuple[Any, list[str]]]:
    """问句多路召回：用关键词 n-gram 的 LIKE OR 取候选，再按命中的 n-gram 覆盖校验。

    仅当直接 FTS/LIKE 无结果时调用。接受条件：至少命中 1 个 >=3 字词/片段，或命中 >=2 个
    不同 2 字片段（避免只因「我妈」「喜欢」之类单个通用片段就认定有证据）。
    """
    grams = _relaxed_grams(query)
    if not grams:
        return []
    patterns: list[str] = []
    for gram in grams:
        escaped = _escape_like(gram)
        patterns.extend([f"%{escaped}%", f"%{escaped}%"])
    match_terms = [
        "(CASE WHEN d.title LIKE ? ESCAPE '\\' OR d.text LIKE ? ESCAPE '\\' THEN 1 ELSE 0 END)"
        for _ in grams
    ]
    match_expr = "(" + " + ".join(match_terms) + ")"
    clauses = [match_expr + " > 0"]
    extra, extra_params = _filter_clauses(types, from_ts, to_ts)
    clauses.extend(extra)
    # 文本顺序：SELECT 里的 match_expr 参数 → WHERE 里的 match_expr 参数 → 过滤 → LIMIT
    params: list[Any] = [*patterns, *patterns, *extra_params, limit]
    sql = (
        "SELECT d.*, " + match_expr + " AS relaxed_score FROM search_doc AS d WHERE "
        + " AND ".join(clauses)
        + " ORDER BY relaxed_score DESC, d.created_at DESC, d.id DESC LIMIT ?"
    )
    rows = conn.execute(sql, params).fetchall()
    verified: list[tuple[Any, list[str]]] = []
    for row in rows:
        haystack = ((row["title"] or "") + "\n" + (row["text"] or "")).casefold()
        matched = [gram for gram in grams if gram.casefold() in haystack]
        matched_bigrams = {gram for gram in matched if len(gram) == 2}
        matched_long = [gram for gram in matched if len(gram) >= 3]
        if not matched_long and len(matched_bigrams) < 2:
            continue
        # 给 snippet/score 优先最长、出现最多的命中片段（如「花生过敏」而不是「花生」）。
        matched.sort(key=lambda gram: (-len(gram), -haystack.count(gram.casefold()), gram))
        verified.append((row, matched))
    return verified


def _make_snippet(text: str, terms: list[str], *, context: int = 64, max_len: int = 200) -> str:
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return ""
    lowered = clean.casefold()
    best: int | None = None
    best_len = 1
    for term in terms:
        needle = term.casefold()
        if not needle:
            continue
        pos = lowered.find(needle)
        if pos >= 0 and (best is None or pos < best):
            best = pos
            best_len = len(needle)
    if best is None:
        return clean[:max_len] + ("…" if len(clean) > max_len else "")
    start = max(0, best - context)
    end = min(len(clean), best + best_len + context)
    if end - start > max_len:
        start = best
        end = min(len(clean), best + max_len)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(clean) else ""
    return prefix + clean[start:end] + suffix


def _score_result(row: Any, terms: list[str], fts_rank: float | None = None) -> float:
    title = (row["title"] or "").casefold()
    text = (row["text"] or "").casefold()
    score = 0.5
    for term in terms:
        needle = term.casefold()
        if not needle:
            continue
        if needle in title:
            score += 0.35
        if needle in text:
            score += 0.15
        score += 0.03 * min(text.count(needle), 5)
    if fts_rank is not None:
        try:
            score += min(0.4, max(0.0, -float(fts_rank)))
        except (TypeError, ValueError):
            pass
    score += TYPE_WEIGHT.get(row["doc_type"], 1.0) * 0.12
    created_at = int(row["created_at"] or 0)
    if created_at > 0:
        age_days = max(0.0, (time.time() - created_at) / 86400.0)
        score += 0.25 * math.exp(-age_days / 45.0)
    return round(score, 6)


def _result_dict(row: Any, terms: list[str], fts_rank: float | None = None) -> dict[str, Any]:
    score = _score_result(row, terms, fts_rank)
    return {
        "doc_type": row["doc_type"],
        "doc_id": row["doc_id"],
        "title": row["title"] or "",
        "snippet": _make_snippet(row["text"] or "", terms),
        "text": row["text"] or "",
        "created_at": row["created_at"],
        "session_id": row["session_id"],
        "source_refs": _load_refs(row["source_refs_json"]),
        "score": score,
    }


def search(
    query: str,
    *,
    types: Any = None,
    date_from: Any = None,
    date_to: Any = None,
    limit: Any = 10,
) -> list[dict[str, Any]]:
    """统一检索：FTS5 trigram（>=3 字符）优先；短词或 FTS 无结果回退 LIKE；
    仍无结果且查询是自然语言问句时，抽取 2–4 字关键词 n-gram / 英文词做多路松弛召回。
    """
    query_text = str(query or "").strip()
    terms = _parse_terms(query_text)
    if not terms:
        return []
    type_list = _normalize_types(types)
    from_ts = _parse_bound(date_from, end=False)
    to_ts = _parse_bound(date_to, end=True)
    try:
        lim = int(limit)
    except (TypeError, ValueError):
        lim = DEFAULT_LIMIT
    if lim <= 0:
        return []
    lim = min(lim, MAX_LIMIT)
    candidate_limit = max(lim * 4, 40)

    fts_terms = [term for term in terms if len(term) >= 3]
    rows: list[Any] = []
    fts_rank_cache: dict[int, float | None] = {}
    relaxed_terms_cache: dict[int, list[str]] = {}
    with read_conn() as conn:
        if fts_terms:
            try:
                fts_rows = _run_fts(conn, fts_terms, type_list, from_ts, to_ts, candidate_limit)
            except sqlite3.OperationalError as exc:
                logger.warning("FTS 查询失败，回退 LIKE：%s", exc)
                fts_rows = []
            if fts_rows:
                rows = fts_rows
                for row in rows:
                    fts_rank_cache[int(row["id"])] = row["fts_rank"]
        if not rows:
            try:
                rows = _run_like(conn, terms, type_list, from_ts, to_ts, candidate_limit)
            except sqlite3.OperationalError as exc:
                logger.warning("LIKE 查询失败：%s", exc)
                rows = []
        if not rows and _looks_like_question(query_text):
            relaxed_candidate_limit = min(max(lim * 10, 100), 400)
            try:
                relaxed_rows = _relaxed_search(
                    conn, query_text, type_list, from_ts, to_ts, relaxed_candidate_limit
                )
            except sqlite3.OperationalError as exc:
                logger.warning("自然语言松弛召回失败：%s", exc)
                relaxed_rows = []
            if relaxed_rows:
                rows = []
                for row, matched_terms in relaxed_rows:
                    rows.append(row)
                    relaxed_terms_cache[int(row["id"])] = matched_terms

    results = [
        _result_dict(
            row,
            relaxed_terms_cache.get(int(row["id"]), terms),
            fts_rank_cache.get(int(row["id"])),
        )
        for row in rows
    ]
    results.sort(
        key=lambda item: (
            item["score"],
            item["created_at"] or 0,
            item["doc_type"],
            item["doc_id"],
        ),
        reverse=True,
    )
    return results[:lim]


def count_docs() -> int:
    with read_conn() as conn:
        row = conn.execute("SELECT COUNT(*) AS n FROM search_doc").fetchone()
    return int(row["n"] or 0)


def stats() -> dict[str, Any]:
    """索引概况（供 stats API / 诊断）：文档数、分类型计数、最近更新时间。"""
    with read_conn() as conn:
        total = conn.execute("SELECT COUNT(*) AS n FROM search_doc").fetchone()["n"]
        by_type = {
            row["doc_type"]: int(row["n"])
            for row in conn.execute(
                "SELECT doc_type, COUNT(*) AS n FROM search_doc GROUP BY doc_type"
            ).fetchall()
        }
        latest = conn.execute("SELECT MAX(updated_at) AS ts FROM search_doc").fetchone()["ts"]
    return {"docs": int(total or 0), "by_type": by_type, "updated_at": latest}

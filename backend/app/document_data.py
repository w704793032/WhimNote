"""会话文档数据加载：导出、右侧预览、AI 排版共用的消息/插图/原始记录读取。"""

import base64
import json
from pathlib import Path
from typing import Any

from . import html_export
from .db import read_conn


def illustration_items(conn: Any, session_id: str, with_data_url: bool) -> list[dict[str, Any]]:
    """读取本场纪要作为插图的图片（按消息顺序、同一张图只保留一次），并带上上下文。"""
    rows = conn.execute(
        "SELECT a.*, m.seq AS msg_seq, m.text AS msg_text, m.created_at AS msg_created_at "
        "FROM attachment a "
        "JOIN message_attachment ma ON a.id = ma.attachment_id "
        "JOIN message m ON m.id = ma.message_id "
        "WHERE m.capture_session_id = ? AND a.mime LIKE 'image/%' "
        "AND ma.resolved_role = 'illustration' ORDER BY m.seq, ma.ordinal",
        (session_id,),
    ).fetchall()
    session_messages = conn.execute(
        "SELECT seq, text FROM message WHERE capture_session_id = ? AND seq IS NOT NULL ORDER BY seq",
        (session_id,),
    ).fetchall()
    message_text_by_seq = {int(row["seq"]): (row["text"] or "").strip() for row in session_messages}
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if row["id"] in seen:
            continue
        path = Path(row["storage_path"])
        if not path.exists() or path.stat().st_size > 30 * 1024 * 1024:
            continue
        seen.add(row["id"])
        seq = int(row["msg_seq"] or 0)
        context = (row["msg_text"] or "").strip()
        # 图片消息没带文字时，用相邻消息作为配图上下文，便于图注与定位。
        if not context and seq:
            for delta in (-1, 1, -2, 2, -3, 3):
                candidate = message_text_by_seq.get(seq + delta, "")
                if candidate:
                    context = candidate
                    break
        item: dict[str, Any] = {
            "attachment_id": row["id"],
            "filename": row["orig_name"],
            "caption": (row["caption"] or "").strip(),
            "description": (row["vision_text"] or "").strip(),
            "context": context,
            "seq": seq,
            "time": int(row["msg_created_at"] or 0),
        }
        if with_data_url:
            data = base64.b64encode(path.read_bytes()).decode("ascii")
            item["data_url"] = f"data:{row['mime']};base64,{data}"
        items.append(item)
    return items


def raw_message_payloads(
    conn: Any,
    session_id: str,
    figure_no_by_attachment: dict[str, int],
    with_data_url: bool,
) -> list[dict[str, Any]]:
    """本场纪要的全部原始用户输入（文字 + 附件），供右侧预览、导出末尾与 AI 排版使用。"""
    messages = conn.execute(
        "SELECT * FROM message WHERE capture_session_id = ? ORDER BY seq ASC, rowid ASC",
        (session_id,),
    ).fetchall()
    labels_by_message: dict[str, list[str]] = {}
    message_ids = [message["id"] for message in messages]
    if message_ids:
        placeholders = ",".join("?" for _ in message_ids)
        label_rows = conn.execute(
            f"SELECT message_id, label FROM message_label WHERE message_id IN ({placeholders})",
            tuple(message_ids),
        ).fetchall()
        for label_row in label_rows:
            labels_by_message.setdefault(label_row["message_id"], []).append(label_row["label"])
    result: list[dict[str, Any]] = []
    for message in messages:
        rows = conn.execute(
            "SELECT a.*, ma.usage_mode AS ma_usage_mode, ma.resolved_role AS ma_resolved_role "
            "FROM message_attachment ma JOIN attachment a ON a.id = ma.attachment_id "
            "WHERE ma.message_id = ? ORDER BY ma.ordinal",
            (message["id"],),
        ).fetchall()
        attachments: list[dict[str, Any]] = []
        for row in rows:
            is_image = row["mime"].startswith("image/")
            figure_no = figure_no_by_attachment.get(row["id"])
            attachment: dict[str, Any] = {
                "id": row["id"],
                "filename": row["orig_name"],
                "mime": row["mime"],
                "size": int(row["size_bytes"] or 0),
                "usage_mode": row["ma_usage_mode"],
                "role": row["ma_resolved_role"] if is_image else "attachment",
                "caption": (row["caption"] or "").strip(),
                "parse_status": row["parse_status"],
                "parse_error": row["parse_error"] or "",
                "figure_no": figure_no,
                "text": "",
            }
            if is_image:
                # 已作为正文插图内嵌的图片，导出时在原始记录里用 JS 复用同一份图片数据；
                # 仅作内容来源/未进入正文的图片才在此处单独内嵌，避免文件体积翻倍。
                if with_data_url and not figure_no:
                    path = Path(row["storage_path"])
                    if path.exists() and path.stat().st_size <= 30 * 1024 * 1024:
                        data = base64.b64encode(path.read_bytes()).decode("ascii")
                        attachment["data_url"] = f"data:{row['mime']};base64,{data}"
            else:
                text = row["text_content"] or ""
                attachment["text"] = text if len(text) <= 6000 else text[:6000] + "…"
            attachments.append(attachment)
        result.append({
            "id": message["id"],
            "seq": message["seq"],
            "kind": message["kind"],
            "text": message["text"] or "",
            "source_url": message["source_url"] if "source_url" in message.keys() else "",
            "source_title": message["source_title"] if "source_title" in message.keys() else "",
            "labels": labels_by_message.get(message["id"], []),
            "created_at": message["created_at"],
            "attachments": attachments,
        })
    return result


def figure_number_map(
    topics: list[dict[str, Any]],
    illustrations: list[dict[str, Any]],
) -> tuple[dict[str, int], list[dict[str, Any]]]:
    figures_by_topic, unmatched = html_export.plan_illustrations(topics, illustrations)
    ordered = html_export.ordered_figures(topics, figures_by_topic, unmatched)
    mapping = {
        str(entry["attachment_id"]): int(entry["figure_no"])
        for entry in ordered
        if entry.get("attachment_id") and entry.get("figure_no")
    }
    return mapping, ordered


def load_document_context(session_id: str, with_data_url: bool = False) -> dict[str, Any] | None:
    """一次性加载渲染/编排一份会话文档所需的全部数据；会话不存在返回 None。"""
    with read_conn() as conn:
        session = conn.execute("SELECT * FROM capture_session WHERE id = ?", (session_id,)).fetchone()
        if session is None:
            return None
        artifact = None
        if session["head_artifact_id"]:
            artifact = conn.execute(
                "SELECT * FROM summary_artifact WHERE id = ?", (session["head_artifact_id"],)
            ).fetchone()
        try:
            content = json.loads(artifact["content_json"]) if artifact is not None else {}
        except Exception:
            content = {}
        if not isinstance(content, dict):
            content = {}
        raw_topics = content.get("topics")
        topics = [topic for topic in raw_topics if isinstance(topic, dict)] if isinstance(raw_topics, list) else []
        illustrations = illustration_items(conn, session_id, with_data_url=with_data_url)
        figure_map, ordered = figure_number_map(topics, illustrations)
        raw_messages = raw_message_payloads(conn, session_id, figure_map, with_data_url=with_data_url)
        ai_row = conn.execute("SELECT * FROM ai_document WHERE session_id = ?", (session_id,)).fetchone()
    return {
        "session": dict(session),
        "artifact": dict(artifact) if artifact is not None else None,
        "content": content,
        "topics": topics,
        "illustrations": illustrations,
        "figure_map": figure_map,
        "figures": ordered,
        "raw_messages": raw_messages,
        "ai_document_row": dict(ai_row) if ai_row is not None else None,
    }
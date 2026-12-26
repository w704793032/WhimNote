import base64
from pathlib import Path
from typing import Any

from .db import now, read_conn, write_tx
from .llm import LLMError, chat_json

IMAGE_PROMPT_VERSION = "image-v1"
CAPTION_PROMPT_VERSION = "caption-v1"

_IMAGE_SYSTEM = """你是会议纪要的图片整理助手。请描述这张图片，并判断它更适合作为「内容来源」还是「纪要插图」。

- 内容来源：图片里有需要纳入纪要的文字、数据、图表、白板、文档截图、界面截图等；
- 纪要插图：照片、场景、装饰、与讨论内容关系较弱的图片。

只输出一个 JSON 对象（不要 Markdown、代码围栏或解释）：
{
  "caption": "不超过 24 字的图注，用于文档插图；直接说明画面内容或作用，不要以「图片显示」开头",
  "description": "图片内容的简短客观描述",
  "text": "图片中可读的关键文字（没有则空字符串）",
  "image_type": "screenshot|document|whiteboard|chart|diagram|photo|other",
  "recommended_role": "source|illustration",
  "reason": "一句话理由"
}
规则：只依据图片本身判断，不编造；无法判断时 recommended_role 给 illustration。
用户已在某条消息里明确选择的用途优先于你的建议。"""

_CAPTION_SYSTEM = """你是文档编辑。请为这张将作为纪要插图的图片写一句图注。

要求：不超过 24 字，直接说明画面内容或作用，不要以「图片显示」开头；可参考用户随图片发送的文字，但不要编造图中没有的信息。
只输出一个 JSON 对象（不要 Markdown、代码围栏或解释）：{"caption": "图注"}"""


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if value is None:
        return ""
    return str(value).strip()


def _fallback_caption(description: str, context: str = "") -> str:
    """模型没给图注时的确定性兜底：取描述首句或随图文字。"""
    for line in description.splitlines():
        piece = line.strip()
        if not piece:
            continue
        for sep in ("。", "；", ";", "，", ","):
            if sep in piece:
                piece = piece.split(sep, 1)[0]
        piece = piece.strip()
        if piece:
            return piece[:32]
    return context.strip().splitlines()[0][:32] if context.strip() else ""


def _normalize(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raw = {}
    role = _as_text(raw.get("recommended_role"))
    if role not in ("source", "illustration"):
        role = "illustration"
    description = _as_text(raw.get("description"))
    return {
        "caption": _as_text(raw.get("caption"))[:80],
        "description": description,
        "text": _as_text(raw.get("text")),
        "image_type": _as_text(raw.get("image_type")) or "other",
        "recommended_role": role,
        "reason": _as_text(raw.get("reason")),
    }


def _usage_modes_for_attachment(attachment_id: str) -> list[str]:
    with read_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT usage_mode FROM message_attachment WHERE attachment_id = ?",
            (attachment_id,),
        ).fetchall()
    return [row["usage_mode"] for row in rows]


def _context_for_attachment(attachment_id: str) -> str:
    """取随图片发送的文字，帮助模型写出贴切的图注。"""
    with read_conn() as conn:
        rows = conn.execute(
            "SELECT m.text AS text FROM message_attachment ma "
            "JOIN message m ON m.id = ma.message_id "
            "WHERE ma.attachment_id = ? AND TRIM(m.text) != '' "
            "ORDER BY CASE WHEN m.seq IS NULL THEN 1 ELSE 0 END, m.seq ASC, m.rowid ASC LIMIT 3",
            (attachment_id,),
        ).fetchall()
    parts = [row["text"].strip() for row in rows if row["text"] and row["text"].strip()]
    return " / ".join(dict.fromkeys(parts))[:300]


def _apply_roles(
    attachment_id: str,
    *,
    recommendation: str,
    vision_text: str,
    vision_status: str,
    caption: str | None = None,
) -> None:
    """写入视觉分析结果与图注，并按每条消息各自的用途刷新图片角色。"""
    auto_role = recommendation if recommendation in ("source", "illustration") else "illustration"
    with write_tx() as conn:
        if caption is None:
            conn.execute(
                "UPDATE attachment SET resolved_role = ?, vision_text = ?, vision_status = ?, "
                "vision_recommendation = ? WHERE id = ?",
                (auto_role, vision_text, vision_status, recommendation if vision_status == "ready" else "", attachment_id),
            )
        else:
            conn.execute(
                "UPDATE attachment SET resolved_role = ?, vision_text = ?, vision_status = ?, "
                "vision_recommendation = ?, caption = ? WHERE id = ?",
                (auto_role, vision_text, vision_status, recommendation if vision_status == "ready" else "", caption[:80], attachment_id),
            )
        conn.execute(
            "UPDATE message_attachment SET resolved_role = CASE usage_mode "
            "WHEN 'source' THEN 'source' "
            "WHEN 'illustration' THEN 'illustration' "
            "WHEN 'auto' THEN ? "
            "ELSE resolved_role END WHERE attachment_id = ?",
            (auto_role, attachment_id),
        )


def _kick_summaries_for_attachment(attachment_id: str) -> None:
    """图片角色变化后，对所有把它作为来源/自动判断的进行中纪要触发一次总结重算。"""
    from .jobs import ensure_rolling_job

    targets: dict[str, int] = {}
    with read_conn() as conn:
        rows = conn.execute(
            "SELECT m.capture_session_id AS session_id, MIN(m.seq) AS min_seq "
            "FROM message_attachment ma "
            "JOIN message m ON m.id = ma.message_id "
            "JOIN capture_session s ON s.id = m.capture_session_id "
            "WHERE ma.attachment_id = ? AND s.status = 'active' "
            "AND ma.usage_mode IN ('auto', 'source') AND m.seq IS NOT NULL "
            "GROUP BY m.capture_session_id",
            (attachment_id,),
        ).fetchall()
    for row in rows:
        targets[row["session_id"]] = max(0, int(row["min_seq"]) - 1)

    for session_id, target_covered in targets.items():
        with write_tx() as conn:
            session = conn.execute("SELECT * FROM capture_session WHERE id = ?", (session_id,)).fetchone()
            if session is None or session["status"] != "active":
                continue
            covered = int(session["last_covered_seq"] or 0)
            conn.execute(
                "UPDATE capture_session SET last_covered_seq = ?, updated_at = ? WHERE id = ?",
                (min(covered, target_covered), now(), session_id),
            )
        ensure_rolling_job(session_id, force=True)


def _mark_failed(attachment_id: str) -> None:
    _apply_roles(
        attachment_id,
        recommendation="illustration",
        vision_text="",
        vision_status="failed",
    )
    _kick_summaries_for_attachment(attachment_id)


async def _caption_only(row: Any, context: str) -> str:
    """为已分析过、但缺少图注的旧图片单独补一句图注（不改变既有角色/推荐）。"""
    path = Path(row["storage_path"])
    if not path.exists():
        return ""
    mime = row["mime"] or "image/png"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    data_url = f"data:{mime};base64,{encoded}"
    payload = {"filename": row["orig_name"], "context": context}
    try:
        raw = await chat_json(
            "caption_image", _CAPTION_SYSTEM, payload, tier="fast", image_data_url=data_url,
            prompt_version=CAPTION_PROMPT_VERSION,
        )
    except (LLMError, Exception):  # noqa: BLE001 - 图注失败不阻塞导出/使用
        return _fallback_caption("", context)
    caption = _as_text((raw or {}).get("caption"))[:80]
    if caption:
        with write_tx() as conn:
            conn.execute("UPDATE attachment SET caption = ? WHERE id = ?", (caption, row["id"]))
        return caption
    return _fallback_caption("", context)


async def analyze_attachment(attachment_id: str, message_id: str | None = None,
                             session_id: str | None = None) -> None:
    """用多模态模型分析图片：提取内容、生成图注；角色按每条消息各自的用途模式落定。"""
    with read_conn() as conn:
        row = conn.execute("SELECT * FROM attachment WHERE id = ?", (attachment_id,)).fetchone()
    if row is None or not row["mime"].startswith("image/"):
        return

    usage_modes = _usage_modes_for_attachment(attachment_id)
    if not usage_modes:
        usage_modes = [row["usage_mode"]]
    context = _context_for_attachment(attachment_id)

    # 已经分析成功：如果这次是插图用途而旧数据没有图注，补一张图注后复用结果。
    if row["vision_status"] == "ready":
        caption = row["caption"] or ""
        caption_changed: str | None = None
        if "illustration" in usage_modes and not caption:
            caption = await _caption_only(row, context)
            if caption:
                caption_changed = caption
        _apply_roles(
            attachment_id,
            recommendation=row["vision_recommendation"] or row["resolved_role"] or "illustration",
            vision_text=row["vision_text"] or "",
            vision_status="ready",
            caption=caption_changed if caption_changed else None,
        )
        _kick_summaries_for_attachment(attachment_id)
        return

    path = Path(row["storage_path"])
    if not path.exists():
        _mark_failed(attachment_id)
        return

    mime = row["mime"] or "image/png"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    data_url = f"data:{mime};base64,{encoded}"
    payload = {
        "filename": row["orig_name"],
        "usage_modes": sorted(set(usage_modes)),
        "context": context,
        "task": "描述图片内容、提取可读文字、生成图注并建议用途（用户明确选择的用途优先）",
    }
    try:
        raw = await chat_json(
            "analyze_image", _IMAGE_SYSTEM, payload, tier="fast", image_data_url=data_url,
            prompt_version=IMAGE_PROMPT_VERSION,
        )
        content = _normalize(raw)
    except LLMError:
        _mark_failed(attachment_id)
        return
    except Exception:  # noqa: BLE001 - 图片分析失败不阻塞纪要
        _mark_failed(attachment_id)
        return

    vision_text = "\n".join(
        item for item in (content["description"], content["text"]) if item
    )[:3000]
    caption = content["caption"] or _fallback_caption(content["description"], context)
    _apply_roles(
        attachment_id,
        recommendation=content["recommended_role"],
        vision_text=vision_text,
        vision_status="ready",
        caption=caption,
    )
    _kick_summaries_for_attachment(attachment_id)
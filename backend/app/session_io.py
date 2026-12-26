"""会话 JSONL 备份导出 / 导入（format: whimnote-session, version: 1）。

- build_session_jsonl(session_id, *, include_files=True) -> (jsonl_text, filename, stats)
- import_session_jsonl(raw_text, *, activate=False, archive_current=False) -> {session_id, session, stats, warnings}

事件顺序：session → attachment* → message* → summary_artifact* → checkpoint* → ai_document?
不导出 llm_call / export 历史；summary_segment 不在 JSONL v1 中，导入不恢复分段行。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import events
from .config import APP_VERSION, get_settings, normalize_auto_summary_seconds
from .db import get_owner_id, next_ulid, now, read_conn, write_tx
from .labels import normalize_labels

logger = logging.getLogger("whimnote.session_io")

BACKUP_FORMAT = "whimnote-session"
BACKUP_VERSION = 1
BACKUP_SUFFIX = "会话备份"
MESSAGE_KINDS = ("text", "attachment", "mixed")
VALID_USAGE_MODES = ("auto", "source", "illustration")
VALID_ROLES = ("source", "illustration")
VALID_PARSE_STATUSES = ("pending", "parsed", "failed", "skipped")
VALID_VISION_STATUSES = ("pending", "ready", "failed", "skipped")
VALID_ARTIFACT_KINDS = ("rolling_draft", "final", "manual_edit")
VALID_ARTIFACT_STATUSES = ("ready", "superseded", "frozen", "failed")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class SessionImportError(ValueError):
    """JSONL 备份无法解析 / 校验失败（API 应映射为 400）。"""


class SessionNotFoundError(LookupError):
    """导出时指定的会话不存在（API 应映射为 404）。"""


class ActiveSessionConflict(RuntimeError):
    """activate=True 且已有进行中的纪要、又未选择归档当前纪要（API 应映射为 409）。"""

    def __init__(
        self,
        message: str,
        *,
        active_session_id: str | None = None,
        active_title: str | None = None,
    ) -> None:
        super().__init__(message)
        self.active_session_id = active_session_id
        self.active_title = active_title


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------

def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _row_get(row: Any, key: str, default: Any = None) -> Any:
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        try:
            return int(value)
        except (OverflowError, ValueError):
            return default
    if isinstance(value, str) and value.strip():
        try:
            return int(value.strip())
        except ValueError:
            return default
    return default


def _opt_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_ts(value: Any, fallback: int) -> int:
    number = _opt_int(value)
    if number is None:
        return int(fallback)
    return number


def _opt_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text.strip() else None


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def _coerce_json_text(
    value: Any,
    expected_type: type,
    default: Any,
    label: str,
    warnings: list[str],
) -> str:
    """把事件里已解析的 JSON 值（或手写备份中的 JSON 字符串）规范成 DB 里的 JSON 文本。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        return _dumps(default)
    parsed = value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            parsed = None
        if parsed is None:
            warnings.append(f"{label} 不是有效的 JSON，已按空值导入")
            return _dumps(default)
    if isinstance(parsed, expected_type):
        return _dumps(parsed)
    warnings.append(f"{label} 的 JSON 结构不符合预期，已按空值导入")
    return _dumps(default)


def _backup_filename(title: str, session_id: str, archived_at: int | None) -> str:
    date_part = time.strftime("%Y-%m-%d", time.localtime(archived_at or now()))
    safe = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", title or "").strip(" .")[:60]
    if not safe:
        safe = "纪要"
    return f"{date_part}_{safe}_{session_id[:6]}_{BACKUP_SUFFIX}.jsonl"


def _attachment_file_path(row: Any, files_dir: Path) -> Path | None:
    candidates: list[Path] = []
    storage = str(_row_get(row, "storage_path", "") or "").strip()
    if storage:
        candidates.append(Path(storage))
    sha = str(_row_get(row, "sha256", "") or "").strip()
    if sha:
        candidates.append(files_dir / sha[:2] / sha)
    for path in candidates:
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------

def build_session_jsonl(
    session_id: str, *, include_files: bool = True
) -> tuple[str, str, dict[str, Any]]:
    """构建会话的 JSONL 备份文本。返回 (jsonl_text, filename, stats)。"""
    settings = get_settings()
    owner_id = get_owner_id()
    files_dir = Path(settings.files_dir)
    exported_at = now()
    warnings: list[str] = []

    with read_conn() as conn:
        session = conn.execute(
            "SELECT * FROM capture_session WHERE id = ? AND owner_id = ?",
            (session_id, owner_id),
        ).fetchone()
        if session is None:
            raise SessionNotFoundError("纪要不存在")
        messages = conn.execute(
            "SELECT * FROM message WHERE capture_session_id = ? "
            "ORDER BY (seq IS NULL) ASC, seq ASC, rowid ASC",
            (session_id,),
        ).fetchall()
        message_ids = [row["id"] for row in messages]
        labels_by_message: dict[str, list[str]] = {}
        if message_ids:
            placeholders = ",".join("?" for _ in message_ids)
            label_rows = conn.execute(
                f"SELECT message_id, label FROM message_label WHERE message_id IN ({placeholders})",
                tuple(message_ids),
            ).fetchall()
            for label_row in label_rows:
                labels_by_message.setdefault(label_row["message_id"], []).append(label_row["label"])

        refs_by_message: dict[str, list[Any]] = {}
        referenced_ids: list[str] = []
        seen_attachment_ids: set[str] = set()
        for message in messages:
            refs = conn.execute(
                "SELECT attachment_id, ordinal, usage_mode, resolved_role FROM message_attachment "
                "WHERE message_id = ? ORDER BY ordinal ASC, rowid ASC",
                (message["id"],),
            ).fetchall()
            refs_by_message[message["id"]] = refs
            for ref in refs:
                attachment_id = ref["attachment_id"]
                if attachment_id not in seen_attachment_ids:
                    seen_attachment_ids.add(attachment_id)
                    referenced_ids.append(attachment_id)

        attachment_rows: dict[str, Any] = {}
        for attachment_id in referenced_ids:
            row = conn.execute("SELECT * FROM attachment WHERE id = ?", (attachment_id,)).fetchone()
            if row is not None:
                attachment_rows[attachment_id] = row

        artifacts = conn.execute(
            "SELECT * FROM summary_artifact WHERE scope = 'session' AND target_id = ? AND owner_id = ? "
            "ORDER BY version ASC, created_at ASC, rowid ASC",
            (session_id, owner_id),
        ).fetchall()
        checkpoints = conn.execute(
            "SELECT * FROM session_checkpoint WHERE session_id = ? AND owner_id = ? "
            "ORDER BY created_at ASC, rowid ASC",
            (session_id, owner_id),
        ).fetchall()
        ai_doc = conn.execute(
            "SELECT * FROM ai_document WHERE session_id = ? AND owner_id = ?",
            (session_id, owner_id),
        ).fetchone()

    # ---- session header ----
    header_session = {
        "id": session["id"],
        "title": session["title"] or "",
        "context": _row_get(session, "context_text", "") or "",
        "status": session["status"],
        "started_at": _as_int(session["started_at"], 0),
        "archived_at": _opt_int(session["archived_at"]),
        "ended_at": _opt_int(_row_get(session, "ended_at")),
        "head_seq": _as_int(session["head_seq"], 0),
        "last_covered_seq": _as_int(session["last_covered_seq"], 0),
        "draft_version": _as_int(session["draft_version"], 0),
        "head_artifact_id": session["head_artifact_id"],
        "final_artifact_id": _row_get(session, "final_artifact_id"),
        "auto_summary_seconds": _as_int(session["auto_summary_seconds"], 0),
        "auto_close_at": _opt_int(_row_get(session, "auto_close_at")),
        "continued_from": _row_get(session, "continued_from", "") or "",
        "created_at": _as_int(session["created_at"], 0),
        "updated_at": _as_int(session["updated_at"], 0),
    }
    header_event = {
        "type": "session",
        "version": BACKUP_VERSION,
        "format": BACKUP_FORMAT,
        "generator": f"whimnote/{APP_VERSION}",
        "exported_at": exported_at,
        "session": header_session,
    }

    # ---- attachments（按消息中首次引用顺序） ----
    attachment_events: list[dict[str, Any]] = []
    files_included = 0
    for attachment_id in referenced_ids:
        row = attachment_rows.get(attachment_id)
        if row is None:
            warnings.append(f"消息引用的附件记录缺失（id={attachment_id}），已在备份中跳过")
            continue
        sha = str(_row_get(row, "sha256", "") or "")
        name = str(_row_get(row, "orig_name", "") or "")
        event_payload: dict[str, Any] = {
            "id": row["id"],
            "sha256": sha,
            "orig_name": name,
            "mime": _row_get(row, "mime", "application/octet-stream") or "application/octet-stream",
            "size_bytes": _as_int(_row_get(row, "size_bytes"), 0),
            "ext": _row_get(row, "ext", "") or "",
            "parse_status": _row_get(row, "parse_status", "pending") or "pending",
            "parse_error": _row_get(row, "parse_error", "") or "",
            "text_content": _row_get(row, "text_content", "") or "",
            "width": _opt_int(_row_get(row, "width")),
            "height": _opt_int(_row_get(row, "height")),
            "page_count": _opt_int(_row_get(row, "page_count")),
            "caption": _row_get(row, "caption", "") or "",
            "vision_text": _row_get(row, "vision_text", "") or "",
            "vision_status": _row_get(row, "vision_status", "skipped") or "skipped",
            "vision_recommendation": _row_get(row, "vision_recommendation", "") or "",
            "usage_mode": _row_get(row, "usage_mode", "auto") or "auto",
            "resolved_role": _row_get(row, "resolved_role", "illustration") or "illustration",
            "created_at": _as_int(_row_get(row, "created_at"), 0),
        }
        if include_files:
            path = _attachment_file_path(row, files_dir)
            if path is None:
                warnings.append(
                    f"附件「{name or attachment_id}」的本地文件缺失，备份中未包含该文件（sha256={sha[:12]}…）"
                )
            else:
                try:
                    raw_bytes = path.read_bytes()
                    event_payload["data_base64"] = base64.b64encode(raw_bytes).decode("ascii")
                    files_included += 1
                except OSError as exc:
                    warnings.append(f"附件「{name or attachment_id}」读取失败，备份中未包含该文件：{exc}")
        attachment_events.append({"type": "attachment", "attachment": event_payload})

    # ---- messages ----
    message_events: list[dict[str, Any]] = []
    label_count = 0
    for message in messages:
        labels = normalize_labels(labels_by_message.get(message["id"], []))
        label_count += len(labels)
        attachment_refs: list[dict[str, Any]] = []
        for ref in refs_by_message.get(message["id"], []):
            if ref["attachment_id"] not in attachment_rows:
                continue
            attachment_refs.append({
                "attachment_id": ref["attachment_id"],
                "ordinal": _as_int(ref["ordinal"], 0),
                "usage_mode": _row_get(ref, "usage_mode", "auto") or "auto",
                "resolved_role": _row_get(ref, "resolved_role", "illustration") or "illustration",
            })
        message_events.append({
            "type": "message",
            "message": {
                "id": message["id"],
                "seq": _opt_int(message["seq"]),
                "role": message["role"] or "user",
                "kind": message["kind"] or "text",
                "text": message["text"] or "",
                "derived_text": message["derived_text"] or "",
                "source_url": _row_get(message, "source_url", "") or "",
                "source_title": _row_get(message, "source_title", "") or "",
                "created_at": _as_int(message["created_at"], 0),
                "labels": labels,
                "attachments": attachment_refs,
            },
        })

    # ---- summary_artifact（全部版本，按 version 升序） ----
    artifact_events: list[dict[str, Any]] = []
    for row in artifacts:
        artifact_id = row["id"]
        content = _json_export_value(row, "content_json", dict, {}, "content_json", artifact_id, warnings)
        source_refs = _json_export_value(row, "source_refs_json", list, [], "source_refs_json", artifact_id, warnings)
        anchors = _json_export_value(row, "anchors_json", list, [], "anchors_json", artifact_id, warnings)
        meta = _json_export_value(row, "meta_json", dict, {}, "meta_json", artifact_id, warnings)
        artifact_events.append({
            "type": "summary_artifact",
            "artifact": {
                "id": artifact_id,
                "version": _as_int(row["version"], 0),
                "kind": row["kind"],
                "status": row["status"],
                "parent_id": row["parent_id"],
                "covered_from_seq": _opt_int(row["covered_from_seq"]),
                "covered_to_seq": _opt_int(row["covered_to_seq"]),
                "content_json": content,
                "md": row["md"] or "",
                "source_refs": source_refs,
                "anchors": anchors,
                "meta": meta,
                "prompt_version": _row_get(row, "prompt_version"),
                "model": _row_get(row, "model"),
                "created_at": _as_int(row["created_at"], 0),
            },
        })

    # ---- checkpoints ----
    checkpoint_events: list[dict[str, Any]] = []
    for row in checkpoints:
        content = _json_export_value(
            row, "content_json", dict, {}, "content_json", str(row["id"]), warnings, label="checkpoint"
        )
        checkpoint_events.append({
            "type": "checkpoint",
            "checkpoint": {
                "id": row["id"],
                "covered_to_seq": _as_int(row["covered_to_seq"], 0),
                "content": content,
                "md": row["md"] or "",
                "model": _row_get(row, "model"),
                "prompt_version": _row_get(row, "prompt_version"),
                "created_at": _as_int(row["created_at"], 0),
            },
        })

    # ---- ai_document（可选） ----
    ai_events: list[dict[str, Any]] = []
    if ai_doc is not None:
        tabs = _json_export_value(
            ai_doc, "tabs_json", list, [], "tabs_json", str(ai_doc["session_id"]), warnings, label="ai_document"
        )
        ai_events.append({
            "type": "ai_document",
            "ai_document": {
                "artifact_id": ai_doc["artifact_id"],
                "head_seq": _as_int(ai_doc["head_seq"], 0),
                "prompt_version": ai_doc["prompt_version"],
                "layout": ai_doc["layout"],
                "kicker": ai_doc["kicker"],
                "tabs": tabs,
                "model": _row_get(ai_doc, "model"),
                "created_at": _as_int(ai_doc["created_at"], 0),
            },
        })

    lines = [_dumps(event) for event in [header_event, *attachment_events, *message_events,
                                         *artifact_events, *checkpoint_events, *ai_events]]
    jsonl_text = "\n".join(lines) + "\n"
    filename = _backup_filename(session["title"] or "", session_id, _opt_int(session["archived_at"]))
    stats: dict[str, Any] = {
        "messages": len(message_events),
        "attachments": len(attachment_events),
        "labels": label_count,
        "summary_artifacts": len(artifact_events),
        "checkpoints": len(checkpoint_events),
        "ai_documents": len(ai_events),
        "bytes": len(jsonl_text.encode("utf-8")),
        "files_included": files_included,
        "warnings": warnings,
    }
    return jsonl_text, filename, stats


def _json_export_value(
    row: Any,
    column: str,
    expected_type: type,
    default: Any,
    label_field: str,
    owner_id: str,
    warnings: list[str],
    *,
    label: str = "总结制品",
) -> Any:
    raw = _row_get(row, column)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        warnings.append(f"{label} {owner_id} 的 {label_field} 不是有效 JSON，已按空值导出")
        return default
    if isinstance(parsed, expected_type):
        return parsed
    warnings.append(f"{label} {owner_id} 的 {label_field} 结构不符合预期，已按空值导出")
    return default


# ---------------------------------------------------------------------------
# 导入
# ---------------------------------------------------------------------------

def _parse_jsonl_lines(raw_text: Any) -> list[dict[str, Any]]:
    if isinstance(raw_text, (bytes, bytearray)):
        try:
            text = bytes(raw_text).decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise SessionImportError("导入内容不是有效的 UTF-8 文本") from exc
    elif isinstance(raw_text, str):
        text = raw_text
    else:
        raise SessionImportError("导入内容格式不正确，应为 JSONL 文本")
    text = text.lstrip("\ufeff")
    if not text.strip():
        raise SessionImportError("导入内容为空，请选择有效的 JSONL 会话备份文件")
    items: list[dict[str, Any]] = []
    for line_number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            item = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise SessionImportError(f"第 {line_number} 行不是有效的 JSON：{exc.msg}") from exc
        if not isinstance(item, dict):
            raise SessionImportError(f"第 {line_number} 行的事件不是 JSON 对象")
        items.append(item)
    if not items:
        raise SessionImportError("导入内容为空，请选择有效的 JSONL 会话备份文件")
    return items


def _valid_seq(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
        return number if number > 0 else None
    return None


def _normalize_refs(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    refs: list[dict[str, Any]] = []
    for position, ref in enumerate(raw):
        if not isinstance(ref, dict):
            continue
        attachment_id = str(ref.get("attachment_id") or "").strip()
        if not attachment_id:
            continue
        usage_mode = str(ref.get("usage_mode") or "auto").strip().lower()
        if usage_mode not in VALID_USAGE_MODES:
            usage_mode = "auto"
        resolved_role = str(ref.get("resolved_role") or "").strip().lower()
        if resolved_role not in VALID_ROLES:
            resolved_role = "source" if usage_mode == "source" else "illustration"
        ordinal = _as_int(ref.get("ordinal"), position)
        refs.append({
            "attachment_id": attachment_id,
            "ordinal": ordinal,
            "usage_mode": usage_mode,
            "resolved_role": resolved_role,
            "_pos": position,
        })
    refs.sort(key=lambda item: (item["ordinal"], item["_pos"]))
    return refs


def import_session_jsonl(
    raw_text: str,
    *,
    activate: bool = False,
    archive_current: bool = False,
) -> dict[str, Any]:
    """解析 JSONL 备份并导入为一个新会话；默认归档，activate=True 时设为进行中。"""
    warnings: list[str] = []
    items = _parse_jsonl_lines(raw_text)

    # ---- session header 校验 ----
    headers = [item for item in items if item.get("type") == "session"]
    if not headers:
        raise SessionImportError("备份中缺少 session 头事件，无法导入；请确认选择的是 WhimNote 会话 JSONL 备份")
    header = headers[0]
    if items and items[0] is not header:
        warnings.append("session 头事件不在首行，已按备份内容继续导入")
    if len(headers) > 1:
        warnings.append("备份中包含多个 session 头事件，仅导入第一个")
    version_value = header.get("version")
    if version_value is None:
        raise SessionImportError("备份缺少格式版本（version），无法确认格式是否兼容")
    version_number: int | None
    try:
        version_number = int(version_value)
    except (TypeError, ValueError):
        version_number = None
    if version_number != BACKUP_VERSION:
        raise SessionImportError(
            f"不支持的会话备份版本：{version_value}（当前仅支持 version {BACKUP_VERSION}）"
        )
    header_format = header.get("format")
    if header_format not in (None, "", BACKUP_FORMAT):
        raise SessionImportError(f"不支持的备份格式：{header_format}（仅支持 {BACKUP_FORMAT}）")
    session_payload = header.get("session")
    if not isinstance(session_payload, dict) or not session_payload:
        raise SessionImportError("session 头事件缺少会话数据（session 字段为空或不是对象），无法导入")

    # ---- 事件分拣 ----
    attachment_events: list[dict[str, Any]] = []
    message_events: list[dict[str, Any]] = []
    artifact_events: list[dict[str, Any]] = []
    checkpoint_events: list[dict[str, Any]] = []
    ai_events: list[dict[str, Any]] = []
    for item in items:
        event_type = str(item.get("type") or "").strip()
        if event_type == "session":
            continue
        if event_type == "attachment":
            payload = item.get("attachment")
            if isinstance(payload, dict):
                attachment_events.append(payload)
            else:
                warnings.append("有一条 attachment 事件缺少 attachment 对象，已忽略")
        elif event_type == "message":
            payload = item.get("message")
            if isinstance(payload, dict):
                message_events.append(payload)
            else:
                warnings.append("有一条 message 事件缺少 message 对象，已忽略")
        elif event_type == "summary_artifact":
            payload = item.get("artifact")
            if isinstance(payload, dict):
                artifact_events.append(payload)
            else:
                warnings.append("有一条 summary_artifact 事件缺少 artifact 对象，已忽略")
        elif event_type == "checkpoint":
            payload = item.get("checkpoint")
            if isinstance(payload, dict):
                checkpoint_events.append(payload)
            else:
                warnings.append("有一条 checkpoint 事件缺少 checkpoint 对象，已忽略")
        elif event_type == "ai_document":
            payload = item.get("ai_document")
            if isinstance(payload, dict):
                ai_events.append(payload)
            else:
                warnings.append("有一条 ai_document 事件缺少 ai_document 对象，已忽略")
        else:
            warnings.append(f"已忽略未知事件类型：{event_type or '（空）'}")

    timestamp = now()
    owner_id = get_owner_id()
    settings = get_settings()
    files_dir = Path(settings.files_dir)

    # ---- 消息 seq 规整 ----
    raw_seqs = [_valid_seq(message.get("seq")) for message in message_events]
    seqs_complete = all(seq is not None for seq in raw_seqs) and len(set(raw_seqs)) == len(raw_seqs)
    indexed_messages = list(enumerate(message_events))
    if seqs_complete:
        ordered_pairs = sorted(indexed_messages, key=lambda pair: (raw_seqs[pair[0]], pair[0]))
        final_seqs = [raw_seqs[pair[0]] for pair in ordered_pairs]
    else:
        ordering = sorted(
            ((raw_seqs[index] if raw_seqs[index] is not None else 10**9, index)
             for index in range(len(message_events))),
            key=lambda item: (item[0], item[1]),
        )
        ordered_pairs = [indexed_messages[index] for _key, index in ordering]
        final_seqs = list(range(1, len(message_events) + 1))
        if message_events:
            warnings.append(f"消息 seq 存在缺失或重复，已按顺序重新编号为 1–{len(message_events)}")

    prepared_messages: list[dict[str, Any]] = []
    referenced_old_ids: set[str] = set()
    for position, (original_index, raw) in enumerate(ordered_pairs):
        text = raw.get("text")
        text = text if isinstance(text, str) else ("" if text is None else str(text))
        derived_text = raw.get("derived_text")
        derived_text = derived_text if isinstance(derived_text, str) else ("" if derived_text is None else str(derived_text))
        source_url = raw.get("source_url")
        source_url = source_url if isinstance(source_url, str) else ("" if source_url is None else str(source_url))
        source_title = raw.get("source_title")
        source_title = source_title if isinstance(source_title, str) else ("" if source_title is None else str(source_title))
        created_at = _as_ts(raw.get("created_at"), timestamp)
        if created_at <= 0:
            created_at = timestamp
        role = str(raw.get("role") or "user").strip() or "user"
        kind_raw = str(raw.get("kind") or "").strip()
        refs = _normalize_refs(raw.get("attachments"))
        for ref in refs:
            referenced_old_ids.add(ref["attachment_id"])
        prepared_messages.append({
            "seq": final_seqs[position],
            "position": position,
            "original_index": original_index,
            "role": role,
            "kind_raw": kind_raw,
            "text": text,
            "derived_text": derived_text,
            "source_url": source_url,
            "source_title": source_title,
            "created_at": created_at,
            "labels": normalize_labels(raw.get("labels")),
            "refs": refs,
        })

    # ---- 附件准备（校验、复用判断、写文件） ----
    prepared_attachments: list[dict[str, Any]] = []
    seen_attachment_ids: set[str] = set()
    for event_payload in attachment_events:
        old_id = str(event_payload.get("id") or "").strip()
        if not old_id:
            warnings.append("有一条附件事件缺少 id，已跳过该附件")
            continue
        if old_id in seen_attachment_ids:
            warnings.append(f"附件事件 id 重复（{old_id}），已忽略重复条目")
            continue
        seen_attachment_ids.add(old_id)
        name = str(event_payload.get("orig_name") or event_payload.get("filename") or "").strip()
        display_name = name or f"附件({old_id[:8]})"
        if old_id not in referenced_old_ids:
            warnings.append(f"附件「{display_name}」未被任何消息引用，已跳过")
            continue

        data_bytes: bytes | None = None
        if "data_base64" in event_payload and event_payload.get("data_base64") is not None:
            encoded = event_payload.get("data_base64")
            if not isinstance(encoded, str):
                warnings.append(f"附件「{display_name}」的 data_base64 格式无效，已跳过该附件")
                continue
            compact = "".join(encoded.split())
            try:
                data_bytes = base64.b64decode(compact, validate=True)
            except (binascii.Error, ValueError):
                warnings.append(f"附件「{display_name}」的 data_base64 无法解码，已跳过该附件")
                continue

        sha = str(event_payload.get("sha256") or "").strip().lower()
        if data_bytes is not None:
            actual_sha = hashlib.sha256(data_bytes).hexdigest()
            if sha and sha != actual_sha:
                warnings.append(f"附件「{display_name}」的 sha256 校验失败，已跳过该附件（不会导入损坏数据）")
                continue
            sha = actual_sha
        if not _SHA256_RE.match(sha):
            warnings.append(f"附件「{display_name}」缺少有效的 sha256，已跳过该附件")
            continue
        if not name:
            name = f"附件-{sha[:8]}"

        text_content = event_payload.get("text_content")
        text_content = text_content if isinstance(text_content, str) else ("" if text_content is None else str(text_content))
        parse_status = str(event_payload.get("parse_status") or "").strip().lower()
        if parse_status not in VALID_PARSE_STATUSES:
            parse_status = "parsed" if text_content else "skipped"
        parse_error = event_payload.get("parse_error")
        parse_error = parse_error if isinstance(parse_error, str) else ("" if parse_error is None else str(parse_error))
        vision_status = str(event_payload.get("vision_status") or "skipped").strip().lower()
        if vision_status not in VALID_VISION_STATUSES:
            vision_status = "skipped"
        usage_mode = str(event_payload.get("usage_mode") or "auto").strip().lower()
        if usage_mode not in VALID_USAGE_MODES:
            usage_mode = "auto"
        resolved_role = str(event_payload.get("resolved_role") or "").strip().lower()
        if resolved_role not in VALID_ROLES:
            resolved_role = "source" if usage_mode == "source" else "illustration"
        mime = str(event_payload.get("mime") or "application/octet-stream").strip() or "application/octet-stream"
        ext = str(event_payload.get("ext") or "").strip().lower().lstrip(".")
        if not ext and "." in name:
            ext = name.rsplit(".", 1)[-1].lower()
        created_at = _as_ts(event_payload.get("created_at"), timestamp)
        if created_at <= 0:
            created_at = timestamp

        prepared_attachments.append({
            "old_id": old_id,
            "new_id": next_ulid(),
            "sha": sha,
            "data": data_bytes,
            "orig_name": name,
            "mime": mime,
            "ext": ext,
            "size_bytes": _as_int(event_payload.get("size_bytes"), 0),
            "parse_status": parse_status,
            "parse_error": parse_error,
            "text_content": text_content,
            "width": _opt_int(event_payload.get("width")),
            "height": _opt_int(event_payload.get("height")),
            "page_count": _opt_int(event_payload.get("page_count")),
            "caption": str(event_payload.get("caption") or ""),
            "vision_text": str(event_payload.get("vision_text") or ""),
            "vision_status": vision_status,
            "vision_recommendation": str(event_payload.get("vision_recommendation") or ""),
            "usage_mode": usage_mode,
            "resolved_role": resolved_role,
            "created_at": created_at,
        })

    # 预查已有附件（同 owner 同 sha256 复用）；真正写入时还会在事务内再查一次。
    existing_by_sha: dict[str, Any] = {}
    with read_conn() as conn:
        for rec in prepared_attachments:
            row = conn.execute(
                "SELECT * FROM attachment WHERE owner_id = ? AND sha256 = ?",
                (owner_id, rec["sha"]),
            ).fetchone()
            if row is not None:
                existing_by_sha[rec["sha"]] = row

    # 冲突前置检查：已有 active 且未选择归档 → 不写任何文件。
    if activate and not archive_current:
        with read_conn() as conn:
            live = conn.execute(
                "SELECT id, title FROM capture_session WHERE owner_id = ? AND status = 'active' LIMIT 1",
                (owner_id,),
            ).fetchone()
        if live is not None:
            raise ActiveSessionConflict(
                f"当前已有进行中的纪要「{live['title']}」，请先归档，或勾选归档当前纪要后再导入。",
                active_session_id=live["id"],
                active_title=live["title"],
            )

    valid_attachments: list[dict[str, Any]] = []
    files_written = 0
    files_missing = 0
    for rec in prepared_attachments:
        if rec["sha"] in existing_by_sha:
            valid_attachments.append(rec)
            continue
        if rec["data"] is not None:
            target = files_dir / rec["sha"][:2] / rec["sha"]
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.exists() or target.stat().st_size != len(rec["data"]):
                    target.write_bytes(rec["data"])
                rec["storage_path"] = str(target)
            except OSError as exc:
                warnings.append(f"附件「{rec['orig_name']}」写入文件失败，已跳过该附件：{exc}")
                continue
            rec["missing_data"] = False
            files_written += 1
        else:
            rec["storage_path"] = str(files_dir / "missing" / rec["sha"])
            rec["missing_data"] = True
            files_missing += 1
            warnings.append(
                f"附件「{rec['orig_name']}」未随备份提供文件数据，已仅恢复元数据（文件暂缺）"
            )
        valid_attachments.append(rec)

    # ---- 总结制品准备（版本号规整、parent 映射、最新版本） ----
    prepared_artifacts: list[dict[str, Any]] = []
    old_artifact_to_new: dict[str, str] = {}
    seen_artifact_ids: set[str] = set()
    for index, artifact in enumerate(artifact_events):
        old_id = str(artifact.get("id") or "").strip()
        if not old_id:
            old_id = f"__artifact_{index}"
            warnings.append("有一条总结制品缺少 id，已生成内部标识继续导入")
        elif old_id in seen_artifact_ids:
            duplicated = old_id
            old_id = f"{old_id}__dup{index}"
            warnings.append(f"总结制品 id 重复（{duplicated}），已重新编号后导入")
        seen_artifact_ids.add(old_id)
        new_id = next_ulid()
        old_artifact_to_new[old_id] = new_id
        kind = str(artifact.get("kind") or "rolling_draft").strip()
        if kind not in VALID_ARTIFACT_KINDS:
            warnings.append(f"总结制品 {old_id} 的 kind 无效（{kind}），已按 rolling_draft 导入")
            kind = "rolling_draft"
        status = str(artifact.get("status") or "ready").strip()
        if status not in VALID_ARTIFACT_STATUSES:
            warnings.append(f"总结制品 {old_id} 的 status 无效（{status}），已按 ready 导入")
            status = "ready"
        raw_version = _as_int(artifact.get("version"), 0)
        prepared_artifacts.append({
            "old_id": old_id,
            "new_id": new_id,
            "kind": kind,
            "status": status,
            "raw_version": raw_version if raw_version > 0 else None,
            "index": index,
            "covered_from_seq": _opt_int(artifact.get("covered_from_seq")),
            "covered_to_seq": _opt_int(artifact.get("covered_to_seq")),
            "created_at": _as_ts(artifact.get("created_at"), timestamp),
            "parent_old": str(artifact.get("parent_id") or "").strip(),
            "content_json": _coerce_json_text(
                artifact.get("content_json"), dict, {}, f"总结制品 {old_id} 的 content_json", warnings
            ),
            "md": str(artifact.get("md") or ""),
            "source_refs_json": _coerce_json_text(
                artifact.get("source_refs"), list, [], f"总结制品 {old_id} 的 source_refs", warnings
            ),
            "anchors_json": _coerce_json_text(
                artifact.get("anchors"), list, [], f"总结制品 {old_id} 的 anchors", warnings
            ),
            "meta_json": _coerce_json_text(
                artifact.get("meta"), dict, {}, f"总结制品 {old_id} 的 meta", warnings
            ),
            "prompt_version": _opt_str(artifact.get("prompt_version")),
            "model": _opt_str(artifact.get("model")),
        })

    prepared_artifacts.sort(
        key=lambda rec: (
            rec["raw_version"] if rec["raw_version"] is not None else 10**9,
            rec["index"],
        )
    )
    seen_versions: set[tuple[str, int]] = set()
    max_version_by_kind: dict[str, int] = {}
    for rec in prepared_artifacts:
        version = rec["raw_version"]
        if version is None:
            version = max_version_by_kind.get(rec["kind"], 0) + 1
            warnings.append(f"总结制品 {rec['old_id']} 缺少有效 version，已按 v{version} 导入")
        elif (rec["kind"], version) in seen_versions:
            bumped = max_version_by_kind.get(rec["kind"], version) + 1
            warnings.append(
                f"总结制品 {rec['old_id']} 的版本号重复（{rec['kind']} v{version}），已改为 v{bumped} 导入"
            )
            version = bumped
        rec["version"] = version
        seen_versions.add((rec["kind"], version))
        max_version_by_kind[rec["kind"]] = max(max_version_by_kind.get(rec["kind"], 0), version)

    by_version = sorted(prepared_artifacts, key=lambda rec: (rec["version"], rec["created_at"], rec["index"]))
    for position, rec in enumerate(by_version):
        rec["superseded_by"] = (
            by_version[position + 1]["new_id"]
            if rec["status"] == "superseded" and position + 1 < len(by_version)
            else None
        )
    for rec in prepared_artifacts:
        parent_old = rec["parent_old"]
        if not parent_old:
            rec["parent_new"] = None
            continue
        mapped_parent = old_artifact_to_new.get(parent_old)
        if mapped_parent is None or mapped_parent == rec["new_id"]:
            warnings.append(f"总结制品 {rec['old_id']} 的 parent_id 无法对应，已断开版本链")
            rec["parent_new"] = None
        else:
            rec["parent_new"] = mapped_parent

    latest_artifact = by_version[-1] if by_version else None
    if latest_artifact is not None:
        covered_candidates = [
            rec["covered_to_seq"] for rec in prepared_artifacts if isinstance(rec["covered_to_seq"], int)
        ]
        covered_max = max(covered_candidates, default=0) or 0
    else:
        covered_max = 0
    draft_version = latest_artifact["version"] if latest_artifact is not None else 0
    head_artifact_id = latest_artifact["new_id"] if latest_artifact is not None else None
    minutes_id = next_ulid() if latest_artifact is not None else None

    # ---- checkpoints 准备 ----
    prepared_checkpoints: list[dict[str, Any]] = []
    for index, checkpoint in enumerate(checkpoint_events):
        content_value = checkpoint.get("content")
        if content_value is None and "content_json" in checkpoint:
            content_value = checkpoint.get("content_json")
        prepared_checkpoints.append({
            "index": index,
            "covered_to_seq": _as_int(checkpoint.get("covered_to_seq"), 0),
            "content_json": _coerce_json_text(
                content_value, dict, {}, f"第 {index + 1} 条 checkpoint 的 content", warnings
            ),
            "md": str(checkpoint.get("md") or ""),
            "model": _opt_str(checkpoint.get("model")),
            "prompt_version": _opt_str(checkpoint.get("prompt_version")),
            "created_at": _as_ts(checkpoint.get("created_at"), timestamp),
        })
    prepared_checkpoints.sort(key=lambda rec: (rec["created_at"], rec["index"]))

    # ---- ai_document 准备（仅最后一条生效） ----
    ai_event = ai_events[-1] if ai_events else None
    if len(ai_events) > 1:
        warnings.append("备份中包含多条 ai_document 事件，仅导入最后一条")
    ai_rec: dict[str, Any] | None = None
    if ai_event is not None:
        old_artifact_id = str(ai_event.get("artifact_id") or "").strip()
        mapped_artifact = old_artifact_to_new.get(old_artifact_id)
        if mapped_artifact is None:
            warnings.append("ai_document 引用的总结制品不在备份中，已跳过 AI 排版记录")
        else:
            ai_head = _as_int(ai_event.get("head_seq"), 0)
            ai_created = _as_ts(ai_event.get("created_at"), timestamp)
            ai_rec = {
                "artifact_id": mapped_artifact,
                "head_seq": ai_head,
                "prompt_version": str(ai_event.get("prompt_version") or ""),
                "layout": str(ai_event.get("layout") or "custom"),
                "kicker": str(ai_event.get("kicker") or ""),
                "tabs_json": _coerce_json_text(
                    ai_event.get("tabs"), list, [], "ai_document 的 tabs", warnings
                ),
                "model": _opt_str(ai_event.get("model")),
                "created_at": ai_created,
            }

    # ---- 会话字段 ----
    title = str(session_payload.get("title") or "").strip() or "未命名纪要"
    context_value = session_payload.get("context")
    if context_value is None:
        context_value = session_payload.get("context_text")
    context_text = str(context_value or "")
    continued_from = str(session_payload.get("continued_from") or "").strip()
    created_at = _as_ts(session_payload.get("created_at"), timestamp)
    if created_at <= 0:
        created_at = timestamp
    started_at = _as_ts(session_payload.get("started_at"), created_at)
    if started_at <= 0:
        started_at = created_at
    ended_at = _opt_int(session_payload.get("ended_at"))
    auto_close_at = _opt_int(session_payload.get("auto_close_at"))
    if activate:
        status = "active"
        archived_at: int | None = None
    else:
        status = "archived"
        original_archived_at = _opt_int(session_payload.get("archived_at"))
        archived_at = original_archived_at if original_archived_at and original_archived_at > 0 else timestamp
    raw_interval = session_payload.get("auto_summary_seconds")
    if raw_interval is None or raw_interval == "":
        auto_summary_seconds = settings.default_auto_summary_seconds
    else:
        auto_summary_seconds = normalize_auto_summary_seconds(raw_interval)
    final_artifact_old = str(session_payload.get("final_artifact_id") or "").strip()
    final_artifact_id = old_artifact_to_new.get(final_artifact_old) if final_artifact_old else None

    head_seq = max(final_seqs) if final_seqs else 0
    last_covered_seq = max(0, min(covered_max, head_seq))
    new_session_id = next_ulid()

    inserted_message_count = 0
    inserted_label_count = 0
    created_attachments = 0
    reused_attachments = 0
    skipped_messages = 0

    with write_tx() as conn:
        if activate:
            live_rows = conn.execute(
                "SELECT id, title FROM capture_session WHERE owner_id = ? AND status = 'active'",
                (owner_id,),
            ).fetchall()
            if live_rows and not archive_current:
                live_row = live_rows[0]
                raise ActiveSessionConflict(
                    f"当前已有进行中的纪要「{live_row['title']}」，请先归档，或勾选归档当前纪要后再导入。",
                    active_session_id=live_row["id"],
                    active_title=live_row["title"],
                )
            if live_rows:
                conn.execute(
                    "UPDATE capture_session SET status = 'archived', archived_at = COALESCE(archived_at, ?), "
                    "updated_at = ? WHERE owner_id = ? AND status = 'active'",
                    (timestamp, timestamp, owner_id),
                )

        conn.execute(
            "INSERT INTO capture_session (id, owner_id, title, context_text, continued_from, status, "
            "started_at, ended_at, archived_at, head_seq, last_covered_seq, draft_version, "
            "head_artifact_id, final_artifact_id, minutes_id, auto_summary_seconds, auto_close_at, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                new_session_id, owner_id, title, context_text, continued_from, status,
                started_at, ended_at, archived_at, head_seq, last_covered_seq, draft_version,
                head_artifact_id, final_artifact_id, minutes_id, auto_summary_seconds, auto_close_at,
                created_at, timestamp,
            ),
        )

        # 1) 附件：事务内再解析一次（同一 sha 复用已有行；新建行设置 ref_count）
        attachment_records: list[dict[str, Any]] = []
        attachment_map: dict[str, str] = {}
        for rec in valid_attachments:
            existing = conn.execute(
                "SELECT id, ref_count, storage_path FROM attachment WHERE owner_id = ? AND sha256 = ?",
                (owner_id, rec["sha"]),
            ).fetchone()
            if existing is not None:
                rec["final_id"] = existing["id"]
                rec["reused"] = True
                rec["existing_ref_count"] = _as_int(existing["ref_count"], 0)
                rec["existing_storage_path"] = existing["storage_path"] or ""
            else:
                rec["final_id"] = rec["new_id"]
                rec["reused"] = False
                rec["existing_ref_count"] = 0
                rec["existing_storage_path"] = ""
            attachment_map[rec["old_id"]] = rec["final_id"]
            attachment_records.append(rec)

        # 2) 消息引用映射与引用计数
        prepared_messages_for_insert: list[dict[str, Any]] = []
        ref_counts: dict[str, int] = {}
        dropped_attachment_ids: set[str] = set()
        for message in prepared_messages:
            final_refs: list[dict[str, Any]] = []
            seen_final_ids: set[str] = set()
            had_dropped_ref = False
            for ref in message["refs"]:
                old_attachment_id = ref["attachment_id"]
                final_attachment_id = attachment_map.get(old_attachment_id)
                if final_attachment_id is None:
                    had_dropped_ref = True
                    dropped_attachment_ids.add(old_attachment_id)
                    continue
                if final_attachment_id in seen_final_ids:
                    continue
                seen_final_ids.add(final_attachment_id)
                final_refs.append({
                    "attachment_id": final_attachment_id,
                    "ordinal": ref["ordinal"],
                    "usage_mode": ref["usage_mode"],
                    "resolved_role": ref["resolved_role"],
                })
                ref_counts[final_attachment_id] = ref_counts.get(final_attachment_id, 0) + 1

            text = message["text"]
            has_text = bool(text.strip())
            has_refs = bool(final_refs)
            kind = message["kind_raw"]
            if had_dropped_ref or kind not in MESSAGE_KINDS:
                kind = "mixed" if (has_text and has_refs) else ("attachment" if has_refs else "text")
            if had_dropped_ref and not has_text and not has_refs:
                skipped_messages += 1
                warnings.append(
                    f"第 {message['seq']} 条消息的附件均无法导入且没有文字，已跳过该消息"
                )
                continue
            prepared_messages_for_insert.append({
                "seq": message["seq"],
                "role": message["role"],
                "kind": kind,
                "text": text,
                "derived_text": message["derived_text"],
                "source_url": message["source_url"],
                "source_title": message["source_title"],
                "created_at": message["created_at"],
                "labels": message["labels"],
                "final_refs": final_refs,
            })

        if dropped_attachment_ids:
            sample_ids = sorted(dropped_attachment_ids)[:5]
            suffix = " 等" if len(dropped_attachment_ids) > 5 else ""
            warnings.append(
                f"有 {len(dropped_attachment_ids)} 个附件未能导入，相关消息中的附件引用已忽略："
                + "、".join(sample_ids) + suffix
            )

        # 3) 写附件（新建 / 复用并累加 ref_count）
        for rec in attachment_records:
            imported_refs = ref_counts.get(rec["final_id"], 0)
            if rec["reused"]:
                if imported_refs:
                    conn.execute(
                        "UPDATE attachment SET ref_count = ? WHERE id = ?",
                        (rec["existing_ref_count"] + imported_refs, rec["final_id"]),
                    )
                reused_attachments += 1
                existing_path = str(rec.get("existing_storage_path") or "")
                if existing_path and not Path(existing_path).is_file():
                    warnings.append(
                        f"复用的已有附件「{rec['orig_name']}」本地文件缺失，仍保留其元数据"
                    )
            else:
                conn.execute(
                    "INSERT INTO attachment (id, owner_id, sha256, size_bytes, mime, ext, storage_path, "
                    "orig_name, parse_status, parse_error, text_content, width, height, page_count, "
                    "usage_mode, resolved_role, caption, vision_text, vision_status, "
                    "vision_recommendation, ref_count, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        rec["final_id"], owner_id, rec["sha"],
                        len(rec["data"]) if rec["data"] is not None else rec["size_bytes"],
                        rec["mime"], rec["ext"], rec["storage_path"], rec["orig_name"],
                        rec["parse_status"], rec["parse_error"], rec["text_content"],
                        rec["width"], rec["height"], rec["page_count"],
                        rec["usage_mode"], rec["resolved_role"], rec["caption"], rec["vision_text"],
                        rec["vision_status"], rec["vision_recommendation"],
                        imported_refs, rec["created_at"],
                    ),
                )
                created_attachments += 1

        # 4) 写消息、message_attachment、message_label
        for message in prepared_messages_for_insert:
            message_id = next_ulid()
            conn.execute(
                "INSERT INTO message (id, owner_id, capture_session_id, seq, client_msg_id, role, kind, "
                "text, derived_text, source_url, source_title, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, 'ready', ?, ?)",
                (
                    message_id, owner_id, new_session_id, message["seq"],
                    message["role"], message["kind"], message["text"], message["derived_text"],
                    message["source_url"], message["source_title"], message["created_at"], timestamp,
                ),
            )
            inserted_message_count += 1
            for ref in message["final_refs"]:
                conn.execute(
                    "INSERT INTO message_attachment (message_id, attachment_id, ordinal, usage_mode, resolved_role) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        message_id, ref["attachment_id"], ref["ordinal"],
                        ref["usage_mode"], ref["resolved_role"],
                    ),
                )
            for label in message["labels"]:
                conn.execute(
                    "INSERT INTO message_label (message_id, label, created_at) VALUES (?, ?, ?)",
                    (message_id, label, timestamp),
                )
                inserted_label_count += 1

        # 5) 写总结制品（parent / superseded_by 采用两段更新，避免自引用顺序问题）
        for rec in prepared_artifacts:
            conn.execute(
                "INSERT INTO summary_artifact (id, owner_id, scope, target_id, kind, version, status, "
                "parent_id, covered_from_seq, covered_to_seq, content_json, md, source_refs_json, "
                "anchors_json, meta_json, prompt_version, model, created_at) "
                "VALUES (?, ?, 'session', ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    rec["new_id"], owner_id, new_session_id, rec["kind"], rec["version"], rec["status"],
                    rec["covered_from_seq"], rec["covered_to_seq"], rec["content_json"], rec["md"],
                    rec["source_refs_json"], rec["anchors_json"], rec["meta_json"],
                    rec["prompt_version"], rec["model"], rec["created_at"],
                ),
            )
        for rec in prepared_artifacts:
            if rec.get("parent_new"):
                conn.execute(
                    "UPDATE summary_artifact SET parent_id = ? WHERE id = ?",
                    (rec["parent_new"], rec["new_id"]),
                )
            if rec.get("superseded_by"):
                conn.execute(
                    "UPDATE summary_artifact SET superseded_by = ? WHERE id = ?",
                    (rec["superseded_by"], rec["new_id"]),
                )

        # 6) 重建 minutes（仅当存在总结制品）
        if latest_artifact is not None and minutes_id is not None:
            conn.execute(
                "INSERT INTO minutes (id, owner_id, session_id, status, head_artifact_id, version, title, "
                "created_at, updated_at) VALUES (?, ?, ?, 'rolling', ?, ?, ?, ?, ?)",
                (
                    minutes_id, owner_id, new_session_id, latest_artifact["new_id"],
                    latest_artifact["version"], title, timestamp, timestamp,
                ),
            )

        # 7) checkpoints
        for checkpoint in prepared_checkpoints:
            conn.execute(
                "INSERT INTO session_checkpoint (id, owner_id, session_id, covered_to_seq, content_json, "
                "md, model, prompt_version, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    next_ulid(), owner_id, new_session_id, checkpoint["covered_to_seq"],
                    checkpoint["content_json"], checkpoint["md"], checkpoint["model"],
                    checkpoint["prompt_version"], checkpoint["created_at"],
                ),
            )

        # 8) ai_document
        if ai_rec is not None:
            conn.execute(
                "INSERT INTO ai_document (session_id, owner_id, artifact_id, head_seq, prompt_version, "
                "layout, kicker, tabs_json, model, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    new_session_id, owner_id, ai_rec["artifact_id"], ai_rec["head_seq"],
                    ai_rec["prompt_version"], ai_rec["layout"], ai_rec["kicker"],
                    ai_rec["tabs_json"], ai_rec["model"], ai_rec["created_at"], timestamp,
                ),
            )

        session_row = conn.execute(
            "SELECT * FROM capture_session WHERE id = ?", (new_session_id,)
        ).fetchone()
        session_dict = dict(session_row) if session_row is not None else {}

    clean_warnings = _dedupe(warnings)
    stats: dict[str, Any] = {
        "messages": inserted_message_count,
        "attachments": created_attachments + reused_attachments,
        "attachments_created": created_attachments,
        "attachments_reused": reused_attachments,
        "attachments_skipped": max(0, len(attachment_events) - (created_attachments + reused_attachments)),
        "labels": inserted_label_count,
        "summary_artifacts": len(prepared_artifacts),
        "checkpoints": len(prepared_checkpoints),
        "ai_documents": 1 if ai_rec is not None else 0,
        "files_written": files_written,
        "files_missing": files_missing,
        "messages_skipped": skipped_messages,
        "bytes": len(raw_text.encode("utf-8")) if isinstance(raw_text, str) else len(raw_text or b""),
    }
    try:
        events.publish(
            "session_imported",
            session_id=new_session_id,
            data={
                "session_id": new_session_id,
                "stats": stats,
                "warnings": clean_warnings,
                "activate": bool(activate),
            },
        )
    except Exception:  # noqa: BLE001 - 事件总线异常不影响导入结果
        logger.warning("发布 session_imported 事件失败", exc_info=True)
    return {
        "session_id": new_session_id,
        "session": session_dict,
        "stats": stats,
        "warnings": clean_warnings,
    }

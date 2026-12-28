"""提醒：CRUD、snooze/done/dismiss、重复规则调度（fire_due_reminders）与 reminder_loop。"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from typing import Any

from .. import events
from ..config import get_settings
from ..db import next_ulid, now, read_conn, write_tx
from ..timeutil import format_local, to_epoch
from . import smtp_helper
from ._common import (
    OWNER_ID,
    clean_channels,
    clean_choice,
    clean_int,
    clean_timezone,
    clean_title,
    dumps,
    loads,
    refs,
)
from .recurrence import RecurrenceRule, next_occurrence, parse_rule

logger = logging.getLogger("whimnote.life.reminders")

STATUSES = ("scheduled", "done", "dismissed")


def serialize_reminder(row: Any) -> dict[str, Any]:
    channels = loads(row["channels_json"], ["in_app"])
    if not isinstance(channels, list) or not channels:
        channels = ["in_app"]
    return {
        "id": row["id"],
        "text": row["text"],
        "remind_at": row["remind_at"],
        "timezone": row["timezone"],
        "recurrence_rule": row["recurrence_rule"] or "",
        "task_id": row["task_id"],
        "event_id": row["event_id"],
        "status": row["status"],
        "next_fire_at": row["next_fire_at"],
        "last_fired_at": row["last_fired_at"],
        "channels": channels,
        "source_refs": loads(row["source_refs_json"], []),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _optional_id(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _required_time(value: Any, field: str, tz: str | None = None) -> int:
    if value is None or value == "":
        raise ValueError(f"{field} 不能为空")
    try:
        return int(to_epoch(value, tz=tz))
    except ValueError as exc:
        raise ValueError(f"{field} 无法解析：{value}") from exc


def _optional_time(value: Any, field: str, tz: str | None = None) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(to_epoch(value, tz=tz))
    except ValueError as exc:
        raise ValueError(f"{field} 无法解析：{value}") from exc


def get_reminder(reminder_id: str) -> dict[str, Any] | None:
    with read_conn() as conn:
        row = conn.execute("SELECT * FROM reminder WHERE id = ?", (reminder_id,)).fetchone()
    return serialize_reminder(row) if row is not None else None


def list_reminders(status: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    normalized: str | None = None
    if status is not None:
        raw = str(status).strip()
        if raw not in ("", "all"):
            if raw not in STATUSES:
                raise ValueError(f"status 不支持：{raw}（可选：{'/'.join(STATUSES)}）")
            normalized = raw
    limit = max(1, min(int(limit or 200), 1000))
    clauses = ["owner_id = ?"]
    params: list[Any] = [OWNER_ID]
    if normalized:
        clauses.append("status = ?")
        params.append(normalized)
    sql = (
        "SELECT * FROM reminder WHERE " + " AND ".join(clauses)
        + " ORDER BY CASE WHEN status = 'scheduled' THEN 0 ELSE 1 END, "
        "CASE WHEN status = 'scheduled' THEN next_fire_at END ASC, "
        "updated_at DESC, id DESC LIMIT ?"
    )
    with read_conn() as conn:
        rows = conn.execute(sql, (*params, limit)).fetchall()
    return [serialize_reminder(row) for row in rows]


def create_reminder(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("提醒数据必须是对象")
    settings = get_settings()
    tz = clean_timezone(data.get("timezone"), settings.timezone)
    text = clean_title(data.get("text"), "提醒内容")
    remind_at = _required_time(data.get("remind_at"), "remind_at", tz)
    rule_raw = data.get("recurrence_rule")
    if rule_raw is None:
        rule_raw = ""
    if not isinstance(rule_raw, str):
        raise ValueError("recurrence_rule 必须是字符串")
    rule_raw = rule_raw.strip()
    parse_rule(rule_raw, tz=tz)  # 校验（非法 → ValueError）
    task_id = _optional_id(data.get("task_id"))
    event_id = _optional_id(data.get("event_id"))
    channels = clean_channels(data.get("channels"))
    source_refs = refs(data.get("source_refs"))
    status = clean_choice(data.get("status"), STATUSES, "status", default="scheduled")
    raw_next = data.get("next_fire_at")
    next_fire_at = remind_at if raw_next is None or raw_next == "" else _required_time(raw_next, "next_fire_at", tz)
    last_fired_at = _optional_time(data.get("last_fired_at"), "last_fired_at", tz)

    reminder_id = next_ulid()
    ts = now()
    with write_tx() as conn:
        conn.execute(
            "INSERT INTO reminder (id, owner_id, text, remind_at, timezone, recurrence_rule, task_id, event_id, "
            "status, next_fire_at, last_fired_at, channels_json, source_refs_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                reminder_id, OWNER_ID, text, remind_at, tz, rule_raw, task_id, event_id,
                status, next_fire_at, last_fired_at, dumps(channels), dumps(source_refs), ts, ts,
            ),
        )
    reminder = get_reminder(reminder_id)
    assert reminder is not None
    events.publish("reminder_changed", data={"id": reminder_id, "action": "created", "reminder": reminder})
    return reminder


def update_reminder(reminder_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise ValueError("更新数据必须是对象")
    settings = get_settings()
    ts = now()
    with write_tx() as conn:
        row = conn.execute("SELECT * FROM reminder WHERE id = ?", (reminder_id,)).fetchone()
        if row is None:
            raise ValueError("提醒不存在")
        values: dict[str, Any] = {
            "text": row["text"],
            "remind_at": int(row["remind_at"]),
            "timezone": row["timezone"],
            "recurrence_rule": row["recurrence_rule"] or "",
            "task_id": row["task_id"],
            "event_id": row["event_id"],
            "status": row["status"],
            "next_fire_at": int(row["next_fire_at"]),
            "last_fired_at": row["last_fired_at"],
            "channels_json": row["channels_json"],
            "source_refs_json": row["source_refs_json"],
        }
        if "timezone" in patch:
            values["timezone"] = clean_timezone(patch["timezone"], settings.timezone)
        tz = values["timezone"]
        if "text" in patch:
            values["text"] = clean_title(patch["text"], "提醒内容")
        remind_at_changed = False
        if "remind_at" in patch:
            new_remind = _required_time(patch["remind_at"], "remind_at", tz)
            remind_at_changed = new_remind != int(row["remind_at"])
            values["remind_at"] = new_remind
        if "recurrence_rule" in patch:
            raw_rule = patch["recurrence_rule"]
            if raw_rule is None:
                raw_rule = ""
            if not isinstance(raw_rule, str):
                raise ValueError("recurrence_rule 必须是字符串")
            raw_rule = raw_rule.strip()
            parse_rule(raw_rule, tz=tz)
            values["recurrence_rule"] = raw_rule
        if "task_id" in patch:
            values["task_id"] = _optional_id(patch["task_id"])
        if "event_id" in patch:
            values["event_id"] = _optional_id(patch["event_id"])
        if "status" in patch:
            values["status"] = clean_choice(patch["status"], STATUSES, "status")
        if "channels" in patch:
            values["channels_json"] = dumps(clean_channels(patch["channels"]))
        if "source_refs" in patch:
            values["source_refs_json"] = dumps(refs(patch["source_refs"]))
        if "last_fired_at" in patch:
            values["last_fired_at"] = _optional_time(patch["last_fired_at"], "last_fired_at", tz)
        if "next_fire_at" in patch:
            if patch["next_fire_at"] is None or patch["next_fire_at"] == "":
                values["next_fire_at"] = values["remind_at"]
            else:
                values["next_fire_at"] = _required_time(patch["next_fire_at"], "next_fire_at", tz)
        elif remind_at_changed:
            values["next_fire_at"] = values["remind_at"]
            if "status" not in patch and row["status"] != "scheduled":
                values["status"] = "scheduled"

        conn.execute(
            "UPDATE reminder SET text=?, remind_at=?, timezone=?, recurrence_rule=?, task_id=?, event_id=?, "
            "status=?, next_fire_at=?, last_fired_at=?, channels_json=?, source_refs_json=?, updated_at=? WHERE id=?",
            (
                values["text"], values["remind_at"], values["timezone"], values["recurrence_rule"],
                values["task_id"], values["event_id"], values["status"], values["next_fire_at"],
                values["last_fired_at"], values["channels_json"], values["source_refs_json"], ts, reminder_id,
            ),
        )
    reminder = get_reminder(reminder_id)
    assert reminder is not None
    events.publish("reminder_changed", data={"id": reminder_id, "action": "updated", "reminder": reminder})
    return reminder


def complete_reminder(reminder_id: str) -> dict[str, Any]:
    ts = now()
    changed = False
    with write_tx() as conn:
        row = conn.execute("SELECT * FROM reminder WHERE id = ?", (reminder_id,)).fetchone()
        if row is None:
            raise ValueError("提醒不存在")
        if row["status"] != "done":
            conn.execute("UPDATE reminder SET status = 'done', updated_at = ? WHERE id = ?", (ts, reminder_id))
            changed = True
    reminder = get_reminder(reminder_id)
    assert reminder is not None
    if changed:
        events.publish("reminder_changed", data={"id": reminder_id, "action": "completed", "reminder": reminder})
    return reminder


def delete_reminder(reminder_id: str) -> dict[str, Any]:
    """软删：status=dismissed。"""
    ts = now()
    changed = False
    with write_tx() as conn:
        row = conn.execute("SELECT * FROM reminder WHERE id = ?", (reminder_id,)).fetchone()
        if row is None:
            raise ValueError("提醒不存在")
        if row["status"] != "dismissed":
            conn.execute("UPDATE reminder SET status = 'dismissed', updated_at = ? WHERE id = ?", (ts, reminder_id))
            changed = True
    reminder = get_reminder(reminder_id)
    assert reminder is not None
    if changed:
        events.publish("reminder_changed", data={"id": reminder_id, "action": "dismissed", "reminder": reminder})
    return reminder


def dismiss_reminder(reminder_id: str) -> dict[str, Any]:
    return delete_reminder(reminder_id)


def snooze_reminder(reminder_id: str, minutes: int = 10, until: Any = None) -> dict[str, Any]:
    """延后下一次触发：until 优先（必须晚于当前时间）；否则 now + minutes 分钟。只改 next_fire_at。"""
    current = get_reminder(reminder_id)
    if current is None:
        raise ValueError("提醒不存在")
    tz = current["timezone"]
    base = now()
    if until is not None and until != "":
        target = _required_time(until, "until", tz)
        if target <= base:
            raise ValueError("until 必须晚于当前时间")
    else:
        mins = clean_int(minutes if minutes is not None else 10, "minutes", minimum=1)
        target = base + mins * 60
    with write_tx() as conn:
        row = conn.execute("SELECT id FROM reminder WHERE id = ?", (reminder_id,)).fetchone()
        if row is None:
            raise ValueError("提醒不存在")
        conn.execute(
            "UPDATE reminder SET status = 'scheduled', next_fire_at = ?, updated_at = ? WHERE id = ?",
            (target, base, reminder_id),
        )
    reminder = get_reminder(reminder_id)
    assert reminder is not None
    events.publish("reminder_changed", data={"id": reminder_id, "action": "snoozed", "reminder": reminder})
    return reminder


# ---------------------------------------------------------------------------
# 调度：fire_due_reminders / reminder_loop
# ---------------------------------------------------------------------------

def _delivery_dict(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": record["id"],
        "reminder_id": record["reminder_id"],
        "occurrence_at": record["occurrence_at"],
        "channel": record["channel"],
        "status": record["status"],
        "attempts": record["attempts"],
        "error": record["error"],
        "sent_at": record["sent_at"],
        "created_at": record["created_at"],
    }


def _parse_rule_for_fire(reminder_id: str, raw: str, tz: str) -> RecurrenceRule | None:
    try:
        return parse_rule(raw, tz=tz)
    except ValueError:
        logger.warning("提醒 %s 的重复规则无法解析，按一次性提醒处理：%r", reminder_id, raw)
        return None


def _fire_once_db(reminder_id: str, ts: int) -> dict[str, Any] | None:
    """事务内 re-check、写 in_app/browser 投递、推进 next_fire_at；重复时仅推进调度位不返回事件。"""
    with write_tx() as conn:
        row = conn.execute(
            "SELECT * FROM reminder WHERE id = ? AND owner_id = ?", (reminder_id, OWNER_ID)
        ).fetchone()
        if row is None or row["status"] != "scheduled" or int(row["next_fire_at"]) > ts:
            return None
        occurrence = int(row["next_fire_at"])
        channels = loads(row["channels_json"], ["in_app"])
        if not isinstance(channels, list) or not channels:
            channels = ["in_app"]
        existing = conn.execute(
            "SELECT id FROM reminder_delivery WHERE reminder_id = ? AND occurrence_at = ? AND channel = 'in_app'",
            (reminder_id, occurrence),
        ).fetchone()
        tz = row["timezone"] or get_settings().timezone
        rule = _parse_rule_for_fire(reminder_id, row["recurrence_rule"] or "", tz)
        if existing is not None:
            # 该 occurrence 已投递过（例如崩溃恢复/状态回拨）：绝不重复发事件，只推进调度位。
            fired_count = int(
                conn.execute(
                    "SELECT COUNT(DISTINCT occurrence_at) FROM reminder_delivery "
                    "WHERE reminder_id = ? AND channel = 'in_app'",
                    (reminder_id,),
                ).fetchone()[0]
            )
            nxt = next_occurrence(
                int(row["remind_at"]), rule, tz=tz, now_ts=ts,
                fired_occurrence=occurrence, fired_count=fired_count,
            )
            new_status = "scheduled" if nxt is not None else "done"
            new_next = int(nxt) if nxt is not None else occurrence
            conn.execute(
                "UPDATE reminder SET status = ?, next_fire_at = ?, updated_at = ? "
                "WHERE id = ? AND status = 'scheduled' AND next_fire_at = ?",
                (new_status, new_next, ts, reminder_id, occurrence),
            )
            return None

        deliveries: list[dict[str, Any]] = []
        target_channels = ["in_app"]
        if "browser" in channels:
            target_channels.append("browser")
        for channel in target_channels:
            delivery_id = next_ulid()
            conn.execute(
                "INSERT INTO reminder_delivery (id, reminder_id, occurrence_at, channel, status, attempts, error, sent_at, created_at) "
                "VALUES (?, ?, ?, ?, 'sent', 1, NULL, ?, ?)",
                (delivery_id, reminder_id, occurrence, channel, ts, ts),
            )
            deliveries.append(
                {
                    "id": delivery_id, "reminder_id": reminder_id, "occurrence_at": occurrence,
                    "channel": channel, "status": "sent", "attempts": 1, "error": None,
                    "sent_at": ts, "created_at": ts,
                }
            )
        fired_count = int(
            conn.execute(
                "SELECT COUNT(DISTINCT occurrence_at) FROM reminder_delivery "
                "WHERE reminder_id = ? AND channel = 'in_app'",
                (reminder_id,),
            ).fetchone()[0]
        )
        nxt = next_occurrence(
            int(row["remind_at"]), rule, tz=tz, now_ts=ts,
            fired_occurrence=occurrence, fired_count=fired_count,
        )
        new_status = "scheduled" if nxt is not None else "done"
        new_next = int(nxt) if nxt is not None else occurrence
        conn.execute(
            "UPDATE reminder SET status = ?, next_fire_at = ?, last_fired_at = ?, updated_at = ? "
            "WHERE id = ? AND status = 'scheduled' AND next_fire_at = ?",
            (new_status, new_next, occurrence, ts, reminder_id, occurrence),
        )
        updated = conn.execute("SELECT * FROM reminder WHERE id = ?", (reminder_id,)).fetchone()
        reminder = serialize_reminder(updated)
    return {
        "reminder": reminder,
        "occurrence_at": occurrence,
        "next_fire_at": (int(nxt) if nxt is not None else None),
        "channels": channels,
        "deliveries": deliveries,
        "email": "email" in channels,
    }


def _insert_delivery(record: dict[str, Any]) -> None:
    try:
        with write_tx() as conn:
            conn.execute(
                "INSERT INTO reminder_delivery (id, reminder_id, occurrence_at, channel, status, attempts, error, sent_at, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record["id"], record["reminder_id"], record["occurrence_at"], record["channel"],
                    record["status"], record["attempts"], record["error"], record["sent_at"], record["created_at"],
                ),
            )
    except sqlite3.IntegrityError:
        logger.warning("邮件投递记录已存在（跳过重复写入）：%s / %s", record["reminder_id"], record["occurrence_at"])


def _email_subject(text: str) -> str:
    clean = " ".join(str(text).split())
    return f"WhimNote 提醒：{clean[:60]}" if clean else "WhimNote 提醒"


def _email_body(reminder: dict[str, Any], occurrence: int) -> str:
    local_time = format_local(occurrence, tz=reminder["timezone"])
    return "\n".join(
        [
            "WhimNote 提醒",
            "",
            reminder["text"],
            "",
            f"时间：{local_time}",
            "",
            "（这是由你本机 WhimNote 按你的设置发出的提醒邮件，收件人是你自己配置的地址。）",
        ]
    )


async def _handle_email(
    reminder: dict[str, Any],
    occurrence: int,
    deliveries: list[dict[str, Any]],
    ts: int,
) -> None:
    settings = get_settings()
    delivery_id = next_ulid()
    base = {
        "id": delivery_id,
        "reminder_id": reminder["id"],
        "occurrence_at": occurrence,
        "channel": "email",
    }
    if not settings.smtp_configured:
        record = {
            **base, "status": "skipped", "attempts": 0,
            "error": "未配置 SMTP（SMTP_HOST/SMTP_FROM/SMTP_TO）", "sent_at": None, "created_at": now(),
        }
        _insert_delivery(record)
        deliveries.append(_delivery_dict(record))
        return
    subject = _email_subject(reminder["text"])
    body = _email_body(reminder, occurrence)
    try:
        await asyncio.to_thread(smtp_helper.send_email, subject, body, settings=settings)
    except Exception as exc:  # noqa: BLE001 - 失败需记录，不影响 SSE 投递
        record_ts = now()
        record = {
            **base, "status": "failed", "attempts": 1,
            "error": (str(exc) or exc.__class__.__name__)[:500], "sent_at": None, "created_at": record_ts,
        }
    else:
        record_ts = now()
        record = {
            **base, "status": "sent", "attempts": 1, "error": None,
            "sent_at": record_ts, "created_at": record_ts,
        }
    _insert_delivery(record)
    deliveries.append(_delivery_dict(record))


async def fire_due_reminders(now_ts: int | None = None) -> list[dict[str, Any]]:
    """扫描并投递所有到期提醒（status=scheduled 且 next_fire_at<=now_ts）。

    - 每个 reminder 在 write_tx 内 re-check；reminder_delivery 唯一键幂等；
    - in_app 始终 sent 并发布 reminder_due；browser 若订阅则记录 sent；
    - email 仅在配置且 channels 含 email 时经 smtplib 发送（记录 sent/failed，未配置记 skipped）；
    - 同步推进 next_fire_at（重复规则）或置 done。
    返回被本次真正触发的提醒（含 occurrence_at 与 deliveries）。
    """
    ts = int(now_ts) if now_ts is not None else now()
    with read_conn() as conn:
        due_rows = conn.execute(
            "SELECT id FROM reminder WHERE owner_id = ? AND status = 'scheduled' AND next_fire_at <= ? "
            "ORDER BY next_fire_at ASC, id ASC",
            (OWNER_ID, ts),
        ).fetchall()
    fired: list[dict[str, Any]] = []
    for due in due_rows:
        outcome = _fire_once_db(due["id"], ts)
        if outcome is None:
            continue
        reminder = outcome["reminder"]
        occurrence = outcome["occurrence_at"]
        deliveries = outcome["deliveries"]
        if outcome["email"]:
            await _handle_email(reminder, occurrence, deliveries, ts)
        payload = {
            "id": reminder["id"],
            "reminder_id": reminder["id"],
            "text": reminder["text"],
            "remind_at": reminder["remind_at"],
            "occurrence_at": occurrence,
            "next_fire_at": outcome["next_fire_at"],
            "status": reminder["status"],
            "timezone": reminder["timezone"],
            "recurrence_rule": reminder["recurrence_rule"],
            "task_id": reminder["task_id"],
            "event_id": reminder["event_id"],
            "channels": reminder["channels"],
        }
        events.publish("reminder_changed", data={"id": reminder["id"], "action": "fired", "reminder": reminder})
        events.publish("reminder_due", data=payload)
        fired.append({**reminder, "occurrence_at": occurrence, "deliveries": deliveries})
    return fired


async def reminder_loop(stop_event: asyncio.Event) -> None:
    """主 lifespan 的提醒扫描协程：每 reminder_poll_seconds 调 fire_due_reminders；stop_event 置位退出。"""
    while not stop_event.is_set():
        try:
            await fire_due_reminders()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - 单次扫描失败不能让调度循环退出
            logger.exception("提醒扫描失败")
        poll = float(getattr(get_settings(), "reminder_poll_seconds", 5) or 5)
        poll = max(0.05, poll)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=poll)
        except asyncio.TimeoutError:
            pass

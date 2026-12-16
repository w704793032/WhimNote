import asyncio
import json
import random
import sqlite3
from typing import Any

from . import images, summarize
from .config import get_settings
from .db import next_ulid, now, read_conn, write_tx

OWNER_ID = "local"


def _json_loads(value: str | None) -> Any:
    if not value:
        return {}
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return {}


def _session(conn: Any, session_id: str) -> Any:
    return conn.execute("SELECT * FROM capture_session WHERE id = ?", (session_id,)).fetchone()


def _live_rolling_job(conn: Any, session_id: str) -> Any:
    return conn.execute(
        "SELECT * FROM job WHERE owner_id = ? AND type = 'rolling_summary' AND dedupe_key = ? "
        "AND status IN ('queued', 'running') ORDER BY created_at DESC LIMIT 1",
        (OWNER_ID, f"rsum:{session_id}"),
    ).fetchone()


def get_live_rolling_job(session_id: str) -> Any:
    with read_conn() as conn:
        return _live_rolling_job(conn, session_id)


def is_summarizing_job(job: Any) -> bool:
    """任务是否处于“模型正在总结/马上开始”的状态；未来排期的自动任务不算。"""
    if job is None:
        return False
    if job["status"] == "running":
        return True
    if job["status"] != "queued":
        return False
    return int(job["scheduled_at"] or 0) <= now() + 1


def _rolling_payload(session_id: str, refresh_all: bool = False) -> str:
    return json.dumps({"session_id": session_id, "refresh_all": bool(refresh_all)})


def ensure_rolling_job(session_id: str, force: bool = False, refresh_all: bool = False) -> str | None:
    """确保会话有一个滚动总结任务。

    规则：只有 active、记录数 ≥ MIN_SUMMARY_RECORDS 时才会生成总结；
    自动总结间隔取 capture_session.auto_summary_seconds（0=不自动）；
    首次总结立即生成，之后每 N 秒最多自动更新一次；
    force=True 为手动总结，立即执行；refresh_all=True 时即使已覆盖全部记录也重新总结一份。
    模型正在总结（或任务已到点即将开始）时，任何新的总结信号都会被忽略，不会重复排队。
    """
    settings = get_settings()
    full_refresh = bool(force and refresh_all)
    with read_conn() as conn:
        session = _session(conn, session_id)
        if session is None or session["status"] != "active":
            return None
        head_seq = int(session["head_seq"] or 0)
        if head_seq < settings.min_summary_records:
            return None
        pending = head_seq - int(session["last_covered_seq"] or 0)
        interval = int(session["auto_summary_seconds"] or 0)
        if full_refresh:
            pass  # 手动重新总结允许 pending <= 0
        elif not force:
            if pending <= 0 or interval <= 0:
                return None
        elif pending <= 0:
            return None

        live = _live_rolling_job(conn, session_id)
        run_at = now()
        if not force and session["head_artifact_id"]:
            artifact = conn.execute(
                "SELECT created_at FROM summary_artifact WHERE id = ?",
                (session["head_artifact_id"],),
            ).fetchone()
            if artifact is not None:
                run_at = max(now(), int(artifact["created_at"]) + interval)

        if live is not None:
            live_scheduled = int(live["scheduled_at"] or 0)
            # 正在总结，或任务已到点马上开始：视为“正在总结”，忽略新的总结信号。
            if live["status"] == "running" or live_scheduled <= now() + 2:
                return live["id"]
            if not force:
                # 自动信号不改变已有排期，避免重复排队。
                return live["id"]
            # 手动触发 + 已有未来排期：有未覆盖记录则提前执行；否则替换为“重新总结”任务。
            if full_refresh and pending <= 0:
                pass
            else:
                with write_tx() as conn:
                    conn.execute(
                        "UPDATE job SET scheduled_at = ?, payload_json = ?, updated_at = ? WHERE id = ?",
                        (now(), _rolling_payload(session_id, False), now(), live["id"]),
                    )
                return live["id"]

        payload = _rolling_payload(session_id, bool(full_refresh and pending <= 0))
        job_id = next_ulid()
        with write_tx() as conn:
            if live is not None:
                conn.execute(
                    "UPDATE job SET status = 'cancelled', updated_at = ? WHERE id = ? AND status = 'queued'",
                    (now(), live["id"]),
                )
            try:
                conn.execute(
                    "INSERT INTO job (id, owner_id, type, dedupe_key, status, payload_json, attempts, max_attempts, "
                    "scheduled_at, created_at, updated_at) "
                    "VALUES (?, ?, 'rolling_summary', ?, 'queued', ?, 0, 5, ?, ?, ?)",
                    (job_id, OWNER_ID, f"rsum:{session_id}", payload, now(), now(), now()),
                )
            except sqlite3.IntegrityError:
                row = _live_rolling_job(conn, session_id)
                return row["id"] if row is not None else None
        return job_id


def cancel_rolling_jobs(session_id: str) -> None:
    """取消尚未开始的滚动总结任务（归档/关闭自动总结时调用）。"""
    with write_tx() as conn:
        conn.execute(
            "UPDATE job SET status = 'cancelled', updated_at = ? "
            "WHERE owner_id = ? AND type = 'rolling_summary' AND dedupe_key = ? AND status = 'queued'",
            (now(), OWNER_ID, f"rsum:{session_id}"),
        )


def reset_rolling_job(session_id: str) -> str | None:
    """会话的自动总结配置变化后重新排期。"""
    cancel_rolling_jobs(session_id)
    return ensure_rolling_job(session_id)


def enqueue_job(job_type: str, dedupe_key: str, payload: dict[str, Any],
                run_at: int | None = None, max_attempts: int = 5) -> str:
    job_id = next_ulid()
    run_at = run_at or now()
    with write_tx() as conn:
        existing = conn.execute(
            "SELECT id FROM job WHERE owner_id = ? AND type = ? AND dedupe_key = ? "
            "AND status IN ('queued', 'running') LIMIT 1",
            (OWNER_ID, job_type, dedupe_key),
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE job SET scheduled_at = ?, payload_json = ?, updated_at = ? WHERE id = ?",
                (run_at, json.dumps(payload, ensure_ascii=False), now(), existing["id"]),
            )
            return existing["id"]
        conn.execute(
            "INSERT INTO job (id, owner_id, type, dedupe_key, status, payload_json, attempts, max_attempts, "
            "scheduled_at, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'queued', ?, 0, ?, ?, ?, ?)",
            (
                job_id, OWNER_ID, job_type, dedupe_key,
                json.dumps(payload, ensure_ascii=False), max_attempts, run_at, now(), now(),
            ),
        )
    return job_id


def get_job(job_id: str) -> Any:
    with read_conn() as conn:
        return conn.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()


def recover_jobs() -> None:
    """进程重启后把中断的 running 任务放回队列。"""
    with write_tx() as conn:
        conn.execute(
            "UPDATE job SET status = 'queued', scheduled_at = ?, updated_at = ?, last_error = COALESCE(last_error, '进程重启中断') "
            "WHERE status = 'running'",
            (now(), now()),
        )


def _claim_job() -> dict[str, Any] | None:
    with write_tx() as conn:
        row = conn.execute(
            "SELECT * FROM job WHERE status = 'queued' AND scheduled_at <= ? "
            "ORDER BY scheduled_at ASC, created_at ASC LIMIT 1",
            (now(),),
        ).fetchone()
        if row is None:
            return None
        attempts = int(row["attempts"] or 0) + 1
        conn.execute(
            "UPDATE job SET status = 'running', attempts = ?, started_at = ?, lease_until = ?, updated_at = ? "
            "WHERE id = ?",
            (attempts, now(), now() + 120, now(), row["id"]),
        )
        claimed = dict(row)
        claimed["attempts"] = attempts
        claimed["status"] = "running"
        return claimed


def _finish_job(job_id: str, status: str, error: str | None = None) -> None:
    with write_tx() as conn:
        conn.execute(
            "UPDATE job SET status = ?, finished_at = ?, last_error = ?, updated_at = ? WHERE id = ?",
            (status, now(), error, now(), job_id),
        )


def _fail_job(job: dict[str, Any], error: str) -> None:
    attempts = int(job["attempts"] or 1)
    max_attempts = int(job["max_attempts"] or 5)
    detail = error[:800]
    if attempts >= max_attempts:
        _finish_job(job["id"], "dead", detail)
        return
    delay = min(10 * (2 ** max(attempts - 1, 0)), 300) + random.randint(0, 5)
    with write_tx() as conn:
        conn.execute(
            "UPDATE job SET status = 'queued', scheduled_at = ?, attempts = ?, last_error = ?, updated_at = ? "
            "WHERE id = ?",
            (now() + delay, attempts, detail, now(), job["id"]),
        )


async def _handle_job(job: dict[str, Any]) -> None:
    payload = _json_loads(job["payload_json"])
    if job["type"] == "analyze_image":
        attachment_id = payload.get("attachment_id")
        if not attachment_id:
            raise ValueError("图片分析任务缺少 attachment_id")
        await images.analyze_attachment(
            attachment_id,
            payload.get("message_id"),
            payload.get("session_id"),
        )
        return
    session_id = payload.get("session_id")
    if not session_id:
        raise ValueError("job 缺少 session_id")
    if job["type"] == "rolling_summary":
        await summarize.run_rolling_summary(session_id, refresh_all=bool(payload.get("refresh_all")))
        ensure_rolling_job(session_id)
    else:
        raise ValueError(f"未知任务类型：{job['type']}")


async def worker_loop(stop_event: asyncio.Event) -> None:
    settings = get_settings()
    while not stop_event.is_set():
        job = _claim_job()
        if job is None:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=settings.jobs_poll_seconds)
            except asyncio.TimeoutError:
                pass
            continue
        try:
            await _handle_job(job)
        except Exception as exc:  # noqa: BLE001 - 任务失败需要记录并重试
            _fail_job(job, str(exc))
        else:
            _finish_job(job["id"], "succeeded")
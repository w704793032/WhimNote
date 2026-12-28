"""系统自检：配置占位符、数据目录、任务队列、近期模型错误与预算，供设置页与技能 doctor 共用。"""

import os
import time
from pathlib import Path
from typing import Any

from .config import AUTO_SUMMARY_OPTIONS, APP_VERSION, get_settings
from .db import get_owner_id, read_conn
from .labels import LABEL_OPTIONS
from .prompts import (
    CHECKPOINT_PROMPT_VERSION,
    ROLLING_PROMPT_VERSION,
    ROLLUP_PROMPT_VERSION,
    SEGMENT_PROMPT_VERSION,
)
from .settings_service import get_llm_config, get_summary_preference, public_llm_config

_PLACEHOLDER_MARKERS = ("change-me", "changeme", "your-api-key", "your_api_key", "replace-me", "请填写", "填写你的")


def _looks_placeholder(value: str) -> bool:
    text = (value or "").strip().lower()
    if not text:
        return False
    return any(marker in text for marker in _PLACEHOLDER_MARKERS)


def _dir_writable(path: str) -> tuple[bool, str]:
    try:
        directory = Path(path)
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / f".whimnote-write-probe-{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True, ""
    except Exception as exc:  # noqa: BLE001 - 诊断自身不能抛错
        return False, str(exc)


def build_diagnostics() -> dict[str, Any]:
    settings = get_settings()
    llm = get_llm_config()
    checks: list[dict[str, Any]] = []
    warnings: list[str] = []

    def add(name: str, ok: bool, *, severity: str = "error", message: str = "", hint: str = "") -> None:
        item: dict[str, Any] = {"name": name, "ok": bool(ok), "severity": severity, "message": message}
        if hint:
            item["hint"] = hint
        checks.append(item)
        if not ok and severity in ("error", "warn"):
            warnings.append(message or name)

    # v0.5.1 起移除访问口令；诊断不再检查 APP_ACCESS_TOKEN。
    configured_or_mock = llm.configured or llm.mock
    add(
        "llm_configured",
        configured_or_mock,
        message="大模型已配置" if llm.configured else ("当前为 Mock 模式（不调用真实模型）" if llm.mock else "大模型未配置：缺少 Base URL / API Key / 模型名"),
        hint="在右上角「设置 → 大模型」填写，或设置 LLM_MOCK=1 仅做离线演示。" if not configured_or_mock else "",
    )
    if llm.mock:
        mock_message = "当前为 Mock 模式：总结/图片分析/排版为确定性假数据，不会调用真实模型。"
        checks.append({"name": "mock_mode", "ok": True, "severity": "warn", "message": mock_message})
        warnings.append(mock_message)
    key_placeholder = _looks_placeholder(llm.api_key) if llm.api_key else False
    add(
        "llm_api_key_configured",
        (bool(llm.api_key) and not key_placeholder) or llm.mock,
        message="API Key 已配置" if (llm.api_key and not key_placeholder) else ("当前为 Mock 模式，无需 API Key" if llm.mock else "API Key 缺失或仍是占位符"),
        hint="设置页填入真实 API Key（只保存在本机数据库）。" if not llm.mock and (not llm.api_key or key_placeholder) else "",
    )
    if llm.base_url and _looks_placeholder(llm.base_url):
        add("llm_base_url_valid", False, message="Base URL 仍是占位符", hint="填写 OpenAI 兼容网关地址，例如 https://ark.cn-beijing.volces.com/api/plan/v3")
    elif llm.base_url and not llm.base_url.startswith(("http://", "https://")):
        add("llm_base_url_valid", False, message=f"Base URL 需以 http:// 或 https:// 开头：{llm.base_url}")
    else:
        add("llm_base_url_valid", True, message="Base URL 格式正确" if llm.base_url else "Base URL 未填写（Mock 模式可忽略）")

    context_window = int(llm.context_window or 0)
    window_ok = 1024 <= context_window <= 1_000_000 and context_window >= int(settings.llm_max_tokens or 0) + 1024
    add(
        "llm_context_window",
        window_ok,
        severity="warn",
        message=f"模型上下文窗口：{context_window} tokens；总结预算：直接 {settings.summary_direct_max_tokens} / 分段 {settings.summary_map_max_tokens} / 归并 {settings.summary_reduce_max_tokens}",
        hint="在设置页或 .env（LLM_CONTEXT_WINDOW）调整；窗口过小可能导致总结被频繁分段或超限。" if not window_ok else "",
    )

    files_ok, files_err = _dir_writable(settings.files_dir)
    exports_ok, exports_err = _dir_writable(settings.exports_dir)
    db_dir_ok, db_dir_err = _dir_writable(str(Path(settings.database_path).parent))
    data_ok = files_ok and exports_ok and db_dir_ok
    add(
        "data_dirs_writable",
        data_ok,
        message="数据目录可写" if data_ok else f"数据目录不可写：{files_err or exports_err or db_dir_err}",
        hint="检查 backend/data 目录权限与磁盘空间。" if not data_ok else "",
    )

    runtime: dict[str, Any] = {
        "database_path": settings.database_path,
        "files_dir": settings.files_dir,
        "exports_dir": settings.exports_dir,
        "db_size_bytes": 0,
        "active_session": None,
        "counts": {},
        "pending_jobs": [],
        "dead_jobs": [],
        "llm_calls_24h": {"ok": 0, "error": 0, "errors_by_type": {}},
        "recent_errors": [],
    }
    try:
        db_path = Path(settings.database_path)
        runtime["db_size_bytes"] = db_path.stat().st_size if db_path.exists() else 0
        since = int(time.time()) - 24 * 3600
        with read_conn() as conn:
            counts = {}
            counts["sessions"] = conn.execute("SELECT COUNT(*) AS n FROM capture_session").fetchone()["n"]
            counts["active_sessions"] = conn.execute("SELECT COUNT(*) AS n FROM capture_session WHERE status = 'active'").fetchone()["n"]
            counts["messages"] = conn.execute("SELECT COUNT(*) AS n FROM message").fetchone()["n"]
            counts["attachments"] = conn.execute("SELECT COUNT(*) AS n FROM attachment").fetchone()["n"]
            for table_name in ("task", "reminder", "calendar_event", "memory_item", "trip", "agent_thread", "search_doc"):
                try:
                    counts[table_name + "s"] = conn.execute(f"SELECT COUNT(*) AS n FROM {table_name}").fetchone()["n"]
                except Exception:
                    counts[table_name + "s"] = 0
            try:
                counts["pending_changes"] = conn.execute("SELECT COUNT(*) AS n FROM change_set WHERE status = 'pending'").fetchone()["n"]
            except Exception:
                counts["pending_changes"] = 0
            job_rows = conn.execute("SELECT status, COUNT(*) AS n FROM job GROUP BY status").fetchall()
            counts["jobs"] = {row["status"]: int(row["n"]) for row in job_rows}
            runtime["counts"] = counts
            active = conn.execute("SELECT * FROM capture_session WHERE status = 'active' ORDER BY created_at DESC LIMIT 1").fetchone()
            if active is not None:
                runtime["active_session"] = {
                    "id": active["id"],
                    "title": active["title"],
                    "head_seq": int(active["head_seq"] or 0),
                    "last_covered_seq": int(active["last_covered_seq"] or 0),
                    "draft_version": int(active["draft_version"] or 0),
                }
            pending = conn.execute(
                "SELECT id, type, status, attempts, max_attempts, scheduled_at, last_error, updated_at FROM job "
                "WHERE status IN ('queued', 'running') ORDER BY created_at ASC LIMIT 10"
            ).fetchall()
            runtime["pending_jobs"] = [dict(row) for row in pending]
            dead = conn.execute(
                "SELECT id, type, attempts, max_attempts, last_error, updated_at FROM job "
                "WHERE status = 'dead' ORDER BY updated_at DESC LIMIT 5"
            ).fetchall()
            runtime["dead_jobs"] = [dict(row) for row in dead]
            call_rows = conn.execute(
                "SELECT status, COALESCE(error_type, '') AS error_type, COUNT(*) AS n FROM llm_call "
                "WHERE created_at >= ? GROUP BY status, error_type",
                (since,),
            ).fetchall()
            calls_24h = {"ok": 0, "error": 0, "errors_by_type": {}}
            for row in call_rows:
                count = int(row["n"] or 0)
                if row["status"] == "ok":
                    calls_24h["ok"] += count
                else:
                    calls_24h["error"] += count
                    key = row["error_type"] or "unknown"
                    calls_24h["errors_by_type"][key] = calls_24h["errors_by_type"].get(key, 0) + count
            runtime["llm_calls_24h"] = calls_24h
            recent_errors = conn.execute(
                "SELECT task, model, COALESCE(error_type, '') AS error_type, error, attempts, created_at FROM llm_call "
                "WHERE status = 'error' ORDER BY created_at DESC LIMIT 5"
            ).fetchall()
            runtime["recent_errors"] = [
                {
                    "task": row["task"],
                    "model": row["model"],
                    "error_type": row["error_type"] or "unknown",
                    "error": (row["error"] or "")[:240],
                    "attempts": row["attempts"],
                    "created_at": row["created_at"],
                }
                for row in recent_errors
            ]
    except Exception as exc:  # noqa: BLE001 - 诊断接口不因查询失败而崩溃
        add("database_readable", False, message=f"读取数据库状态失败：{exc}", hint="确认数据库文件完整且未被其它进程损坏。")
    else:
        add("database_readable", True, message="数据库可读")

    dead_jobs = runtime.get("dead_jobs") or []
    add(
        "no_dead_jobs",
        len(dead_jobs) == 0,
        severity="warn",
        message="任务队列正常" if not dead_jobs else f"有 {len(dead_jobs)} 个任务失败终止（dead），请查看任务错误并在总结页重试",
        hint="常见原因：模型限流/超时、API Key 或模型配置错误、返回非法 JSON；修正后在总结页点「手动总结」。" if dead_jobs else "",
    )
    llm_errors = runtime.get("llm_calls_24h", {}).get("error", 0)
    if llm_errors:
        breakdown = "、".join(f"{key}: {value}" for key, value in sorted((runtime.get("llm_calls_24h", {}).get("errors_by_type") or {}).items())) or "unknown"
        add(
            "llm_recent_errors",
            False,
            severity="warn",
            message=f"近 24 小时有 {llm_errors} 次模型调用失败（{breakdown}）",
            hint="可查看下方最近错误；限流/超时会自动重试，配置类错误需在设置中修正。",
        )
    else:
        add("llm_recent_errors", True, message="近 24 小时无模型调用错误")

    # v0.6 连接能力与提醒通道（只读状态；不返回任何密钥）。
    add(
        "amap_configured",
        settings.amap_configured,
        severity="warn",
        message="高德已配置（地点/路线/天气可用）" if settings.amap_configured else "高德未配置：行程将使用估算路线，地点搜索/天气不可用（仍可手工添加候选）",
        hint="在 .env 设置 AMAP_WEB_SERVICE_KEY；不需要地图时可不配 AMAP_JS_KEY。" if not settings.amap_configured else "",
    )
    add(
        "smtp_configured",
        settings.smtp_configured,
        severity="info",
        message="SMTP 邮件提醒已配置" if settings.smtp_configured else "SMTP 邮件提醒未配置：提醒只在页面/浏览器通知（需后端常驻且页面打开）",
        hint="如需关屏提醒，在 .env 配置 SMTP_HOST/SMTP_FROM/SMTP_TO 等。" if not settings.smtp_configured else "",
    )
    add(
        "llm_tool_calling",
        (llm.configured and not llm.mock) or llm.mock,
        severity="warn",
        message=("Agent 工具调用：" + settings.llm_tool_protocol + "（native 优先，可降级 JSON action）") if not llm.mock else "Mock 模式：Agent 工具调用不访问真实模型",
        hint="若主助理提示工具不支持，请在设置中换用支持 function calling 的模型，或设 LLM_TOOL_PROTOCOL=json。",
    )
    capabilities = {
        "supports_images": llm.supports_images,
        "url_import": settings.url_import_enabled,
        "document_extract": True,
        "labels": True,
        "jsonl": True,
        "sse": True,
        "hierarchical_summary": True,
        "agent_core": True,
        "tasks": True,
        "reminders": True,
        "calendar": True,
        "memory": True,
        "recall": True,
        "trips": True,
        "briefing": True,
        "smtp": settings.smtp_configured,
        "amap": settings.amap_configured,
        "tool_calling": True,
    }
    ok = all(item["ok"] for item in checks if item.get("severity") == "error")
    return {
        "version": APP_VERSION,
        "generated_at": int(time.time()),
        "ok": ok,
        "checks": checks,
        "warnings": warnings,
        "runtime": runtime,
        "config": {
            "llm": public_llm_config(),
            "summary": {
                "min_records": settings.min_summary_records,
                "default_auto_seconds": settings.default_auto_summary_seconds,
                "auto_options": list(AUTO_SUMMARY_OPTIONS),
                "direct_max_tokens": settings.summary_direct_max_tokens,
                "map_max_tokens": settings.summary_map_max_tokens,
                "reduce_max_tokens": settings.summary_reduce_max_tokens,
                "reduce_fanout": settings.summary_reduce_fanout,
                "preference": get_summary_preference(),
            },
            "capabilities": capabilities,
            "url_import": {
                "enabled": settings.url_import_enabled,
                "max_chars": settings.url_import_max_chars,
                "timeout_seconds": settings.url_import_timeout_seconds,
                "allow_private": settings.url_import_allow_private,
            },
            "labels": {"options": LABEL_OPTIONS},
            "prompt_versions": {
                "rolling": ROLLING_PROMPT_VERSION,
                "segment": SEGMENT_PROMPT_VERSION,
                "rollup": ROLLUP_PROMPT_VERSION,
                "checkpoint": CHECKPOINT_PROMPT_VERSION,
            },
        },
    }
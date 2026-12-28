import asyncio
import html as html_lib
import json
import random
import re
import time
from typing import Any

import httpx

from .config import get_settings
from .db import get_owner_id, next_ulid, now, write_tx
from .settings_service import get_llm_config


class LLMError(RuntimeError):
    """模型调用/解析失败；带结构化错误类型，供 UI、Agent 与诊断区分重试策略。"""

    def __init__(
        self,
        message: str,
        *,
        error_type: str = "unknown",
        status_code: int | None = None,
        retryable: bool = False,
        attempts: int = 1,
    ) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.status_code = status_code
        self.retryable = retryable
        self.attempts = attempts


def model_for(tier: str) -> str:
    config = get_llm_config()
    if config.mock:
        return "mock"
    return config.model_strong if tier == "strong" else config.model_fast


def _record_call(
    task: str,
    model: str,
    usage: dict[str, Any],
    latency_ms: int,
    status: str,
    error: str | None = None,
    *,
    error_type: str | None = None,
    prompt_version: str | None = None,
    attempts: int | None = None,
) -> None:
    try:
        with write_tx() as conn:
            conn.execute(
                "INSERT INTO llm_call (id, owner_id, task, model, prompt_tokens, completion_tokens, latency_ms, status, error, "
                "error_type, prompt_version, attempts, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (next_ulid(), get_owner_id(), task, model,
                 usage.get("prompt_tokens"), usage.get("completion_tokens"),
                 latency_ms, status, error, error_type, prompt_version, attempts, now()),
            )
    except Exception:
        pass


def _parse_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", cleaned, re.S)
    if fence:
        cleaned = fence.group(1).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        raise LLMError(f"模型未返回 JSON：{text[:200]}", error_type="invalid_json")
    candidate = cleaned[start:end + 1]
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise LLMError(f"JSON 解析失败：{exc}；内容片段：{candidate[:200]}", error_type="invalid_json") from exc
    if not isinstance(parsed, dict):
        raise LLMError("模型返回的 JSON 不是对象", error_type="invalid_json")
    return parsed


def _classify_http_status(status: int) -> tuple[str, bool]:
    if status == 429:
        return "rate_limit", True
    if status == 408:
        return "timeout", True
    if status >= 500:
        return "overload", True
    if status in (401, 403):
        return "auth", False
    if status == 404:
        return "config", False
    if status in (400, 405, 413, 422):
        return "bad_request", False
    return "http_error", False


def _classify_exception(exc: Exception) -> LLMError:
    if isinstance(exc, LLMError):
        return exc
    if isinstance(exc, httpx.HTTPStatusError):
        status = int(exc.response.status_code)
        kind, retryable = _classify_http_status(status)
        snippet = (exc.response.text or "")[:300]
        return LLMError(f"LLM HTTP {status}: {snippet}", error_type=kind, status_code=status, retryable=retryable)
    if isinstance(exc, httpx.TimeoutException):
        return LLMError(f"LLM 调用超时：{exc}", error_type="timeout", retryable=True)
    if isinstance(exc, httpx.HTTPError):
        return LLMError(f"LLM 网络错误：{exc}", error_type="network", retryable=True)
    return LLMError(f"LLM 调用失败：{exc}", error_type="unknown", retryable=False)


async def _post_chat(config: Any, body: dict[str, Any], *, timeout_seconds: float) -> dict[str, Any]:
    """单次 HTTP 请求；连接超时与读超时分离，供上层重试。"""
    timeout = httpx.Timeout(float(timeout_seconds), connect=min(10.0, float(timeout_seconds)))
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(
            f"{config.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {config.api_key}"},
            json=body,
        )
        response.raise_for_status()
        try:
            data = response.json()
        except ValueError as exc:
            raise LLMError(
                "LLM 返回内容不是合法 JSON",
                error_type="invalid_response",
                status_code=int(response.status_code),
                retryable=True,
            ) from exc
    if not isinstance(data, dict):
        raise LLMError("LLM 返回结构异常", error_type="invalid_response", retryable=True)
    if data.get("error") and not data.get("choices"):
        raise LLMError(f"LLM 返回错误：{str(data.get('error'))[:300]}", error_type="provider_error", retryable=False)
    return data


async def chat_json(
    task: str,
    system: str,
    payload: dict[str, Any],
    tier: str = "fast",
    max_tokens: int | None = None,
    temperature: float = 0.2,
    image_data_url: str | None = None,
    timeout_seconds: float | None = None,
    prompt_version: str | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    config = get_llm_config()
    if config.mock:
        return _mock_response(task, payload)
    if not config.configured:
        raise LLMError(
            "LLM 未配置：请在前端「设置 → 大模型」中填写 Base URL / API Key / 模型",
            error_type="config",
            retryable=False,
        )

    model = model_for(tier)
    limit = max_tokens or settings.llm_max_tokens
    user_content: Any = json.dumps(payload, ensure_ascii=False)
    if image_data_url:
        user_content = [
            {"type": "text", "text": json.dumps(payload, ensure_ascii=False)},
            {"type": "image_url", "image_url": {"url": image_data_url}},
        ]
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user_content},
        ],
        "temperature": temperature,
        "max_tokens": limit,
    }
    max_attempts = 1 + max(0, int(settings.llm_max_retries))
    base_delay = max(0.05, float(settings.llm_retry_base_seconds))
    cap = max(base_delay, 8.0)
    timeout = float(timeout_seconds or settings.llm_timeout_seconds)
    data: dict[str, Any] | None = None
    used_attempts = 1
    for attempt in range(1, max_attempts + 1):
        used_attempts = attempt
        started = time.time()
        try:
            data = await _post_chat(config, body, timeout_seconds=timeout)
            break
        except Exception as exc:  # noqa: BLE001 - 统一分类后决定是否重试
            err = _classify_exception(exc)
            err.attempts = attempt
            latency = int((time.time() - started) * 1000)
            if err.retryable and attempt < max_attempts:
                wait = random.uniform(0, min(cap, base_delay * (2 ** (attempt - 1))))
                await asyncio.sleep(wait)
                continue
            _record_call(
                task, model, {}, latency, "error", str(err),
                error_type=err.error_type, prompt_version=prompt_version, attempts=attempt,
            )
            raise err from exc
    if data is None:  # pragma: no cover - 循环必然返回或抛错
        raise LLMError("LLM 调用失败：未获得响应", error_type="unknown")
    latency = int((time.time() - started) * 1000)
    usage = data.get("usage") or {}
    choices = data.get("choices") or []
    content = ""
    if choices:
        content = (choices[0].get("message") or {}).get("content") or ""
    if not content.strip():
        _record_call(
            task, model, usage, latency, "error", "empty content",
            error_type="empty", prompt_version=prompt_version, attempts=used_attempts,
        )
        raise LLMError("模型返回空内容（若为推理模型，请调大 LLM_MAX_TOKENS）", error_type="empty", attempts=used_attempts)
    try:
        parsed = _parse_json_object(content)
    except LLMError as exc:
        _record_call(
            task, model, usage, latency, "error", "invalid json",
            error_type=exc.error_type, prompt_version=prompt_version, attempts=used_attempts,
        )
        raise LLMError(str(exc), error_type=exc.error_type, attempts=used_attempts) from exc
    _record_call(
        task, model, usage, latency, "ok",
        error_type=None, prompt_version=prompt_version, attempts=used_attempts,
    )
    return parsed


def _mock_esc(value: Any) -> str:
    return html_lib.escape(str(value or ""), quote=True)


def _mock_figure_block(figures: list[dict[str, Any]]) -> str:
    numbers: list[int] = []
    for figure in figures:
        try:
            number = int(figure.get("figure_no"))
        except (TypeError, ValueError):
            continue
        if number > 0 and number not in numbers:
            numbers.append(number)
    if not numbers:
        return ""
    placeholders = "".join(f"<figure data-fig=\"{number}\"></figure>" for number in numbers)
    return f"<div class=\"figures\">{placeholders}</div>"


def _mock_compose_document(payload: dict[str, Any]) -> dict[str, Any]:
    """离线模式 AI 排版：按内容类型生成两页左右的确定性 HTML，验证安全清洗/插图占位/多标签链路。"""
    session = payload.get("session") or {}
    summary = payload.get("summary") or {}
    raw_figures = [item for item in (payload.get("figures") or []) if isinstance(item, dict)]
    hint = str(payload.get("layout_hint") or "custom")
    layout = hint if hint in ("tutorial", "meeting", "report", "review", "guide", "checklist") else "custom"
    title_text = f"{session.get('title') or ''} {session.get('context') or ''}"
    if layout == "custom":
        if any(word in title_text for word in ("教程", "步骤", "操作", "配置", "安装", "流程")):
            layout = "tutorial"
        elif any(word in title_text for word in ("会议", "讨论", "评审", "周会", "例会")):
            layout = "meeting"
        elif any(word in title_text for word in ("复盘", "回顾")):
            layout = "review"
        elif any(word in title_text for word in ("报告", "调研", "分析")):
            layout = "report"
        else:
            layout = "custom"

    topics_raw = summary.get("topics") if isinstance(summary.get("topics"), list) else []
    topics: list[tuple[str, list[str]]] = []
    for topic in topics_raw:
        if not isinstance(topic, dict):
            continue
        title = str(topic.get("title") or "议题").strip()
        points = [str(point).strip() for point in (topic.get("points") or []) if str(point).strip()]
        topics.append((title, points))

    by_slot: dict[tuple[int, int | None], list[dict[str, Any]]] = {}
    extras: list[dict[str, Any]] = []
    for figure in raw_figures:
        topic_index = figure.get("topic_index")
        point_index = figure.get("point_index")
        if isinstance(topic_index, int) and 0 <= topic_index < len(topics):
            points = topics[topic_index][1]
            if isinstance(point_index, int) and 0 <= point_index < len(points):
                by_slot.setdefault((topic_index, point_index), []).append(figure)
            else:
                by_slot.setdefault((topic_index, None), []).append(figure)
        else:
            extras.append(figure)

    placed: set[int] = set()

    def take(figures: list[dict[str, Any]]) -> list[dict[str, Any]]:
        fresh: list[dict[str, Any]] = []
        for figure in figures:
            try:
                number = int(figure.get("figure_no"))
            except (TypeError, ValueError):
                continue
            if number in placed:
                continue
            placed.add(number)
            fresh.append(figure)
        return fresh

    overview = str(summary.get("overview") or "").strip()
    first_label = {
        "tutorial": "教程正文", "guide": "指南正文", "meeting": "会议纪要",
        "report": "报告正文", "review": "复盘正文", "checklist": "检查清单", "custom": "图文纪要",
    }.get(layout, "图文纪要")
    kicker_suffix = {
        "tutorial": "图文教程", "guide": "操作指南", "meeting": "会议纪要",
        "report": "分析报告", "review": "复盘笔记", "checklist": "检查清单", "custom": "图文纪要",
    }.get(layout, "图文纪要")

    first_sections: list[str] = []
    if overview:
        first_sections.append(
            f"<section class=\"section\"><h2>概述</h2><p class=\"ai-lead\">{_mock_esc(overview)}</p></section>"
        )
    use_steps = layout in ("tutorial", "guide", "checklist")
    for topic_index, (topic_title, points) in enumerate(topics):
        if use_steps:
            steps: list[str] = []
            for point_index, point in enumerate(points):
                figures = take(by_slot.get((topic_index, point_index), []))
                steps.append(
                    f"<div class=\"ai-step\"><span class=\"ai-step-no\">{point_index + 1:02d}</span>"
                    f"<div class=\"ai-step-body\"><div class=\"ai-step-title\">{_mock_esc(point)}</div>"
                    f"{_mock_figure_block(figures)}</div></div>"
                )
            extras_block = _mock_figure_block(take(by_slot.get((topic_index, None), [])))
            if steps:
                first_sections.append(
                    f"<section class=\"section\"><h2>{_mock_esc(topic_title)}</h2>"
                    f"<div class=\"ai-steps\">{''.join(steps)}</div>{extras_block}</section>"
                )
            elif extras_block:
                first_sections.append(
                    f"<section class=\"section\"><h2>{_mock_esc(topic_title)}</h2>{extras_block}</section>"
                )
        else:
            rows: list[str] = []
            for point_index, point in enumerate(points):
                figures = take(by_slot.get((topic_index, point_index), []))
                rows.append(
                    f"<div class=\"point-row\"><span class=\"point-dot\"></span>"
                    f"<span class=\"point-text\">{_mock_esc(point)}</span></div>{_mock_figure_block(figures)}"
                )
            rows.append(_mock_figure_block(take(by_slot.get((topic_index, None), []))))
            first_sections.append(
                f"<section class=\"section\"><h2>{_mock_esc(topic_title)}</h2><div class=\"topic-card\">{''.join(rows)}</div></section>"
            )
    unmatched = take(extras)
    if unmatched:
        first_sections.append(
            f"<section class=\"section\"><h2>其他配图</h2>{_mock_figure_block(unmatched)}</section>"
        )
    if not first_sections:
        first_sections.append("<p class=\"ai-lead\">本场纪要暂无正文内容，请查看「原始记录」标签页。</p>")
    tabs: list[dict[str, str]] = [{"label": first_label, "html": "".join(first_sections)}]

    decisions = [str(item).strip() for item in (summary.get("decisions") or []) if str(item).strip()]
    actions = [item for item in (summary.get("action_items") or []) if isinstance(item, dict) and str(item.get("task") or "").strip()]
    questions = [str(item).strip() for item in (summary.get("open_questions") or []) if str(item).strip()]

    second_sections: list[str] = []
    if decisions or actions or questions:
        if decisions:
            items_html = "".join(f"<li>{_mock_esc(item)}</li>" for item in decisions)
            second_sections.append(
                "<section class=\"section\"><h2>关键决议</h2>"
                f"<div class=\"ai-callout is-ok\"><div class=\"ai-callout-title\">已达成</div>"
                f"<div class=\"ai-callout-body\"><ul>{items_html}</ul></div></div></section>"
            )
        if actions:
            action_html: list[str] = []
            for item in actions:
                task = _mock_esc(item.get("task"))
                meta_bits = []
                if item.get("owner"):
                    meta_bits.append(f"负责人：{_mock_esc(item.get('owner'))}")
                if item.get("due"):
                    meta_bits.append(f"截止：{_mock_esc(item.get('due'))}")
                meta_html = f" <span class=\"ai-muted\">（{'；'.join(meta_bits)}）</span>" if meta_bits else ""
                action_html.append(f"<li><strong>{task}</strong>{meta_html}</li>")
            second_sections.append(
                "<section class=\"section\"><h2>待办清单</h2>"
                f"<ul class=\"ai-checklist\">{''.join(action_html)}</ul></section>"
            )
        if questions:
            items_html = "".join(f"<li>{_mock_esc(item)}</li>" for item in questions)
            second_sections.append(
                "<section class=\"section\"><h2>待确认</h2>"
                f"<div class=\"ai-callout is-warn\"><div class=\"ai-callout-title\">需要进一步确认</div>"
                f"<div class=\"ai-callout-body\"><ul>{items_html}</ul></div></div></section>"
            )
        tabs.append({"label": "决议与待办" if (decisions or actions) else "待确认", "html": "".join(second_sections)})
    elif any(points for _, points in topics):
        table_rows: list[str] = []
        row_number = 0
        for topic_index, (topic_title, points) in enumerate(topics):
            for point_index, point in enumerate(points):
                row_number += 1
                refs = [f"图 {int(f.get('figure_no'))}" for f in by_slot.get((topic_index, point_index), []) if f.get("figure_no")]
                table_rows.append(
                    f"<tr><td>{row_number}</td><td>{_mock_esc(topic_title)}</td>"
                    f"<td>{_mock_esc(point)}</td><td>{_mock_esc('、'.join(refs) or '—')}</td></tr>"
                )
        table_html = (
            "<section class=\"section\"><h2>操作速查</h2>"
            "<p class=\"ai-muted\">按顺序执行；可结合「配图」与「原始记录」核对上下文。</p>"
            f"<div class=\"ai-table-wrap\"><table class=\"ai-table\"><thead><tr><th>#</th><th>主题</th><th>步骤 / 要点</th><th>配图</th></tr></thead><tbody>{''.join(table_rows)}</tbody></table></div></section>"
        )
        tabs.append({"label": "操作速查" if use_steps else "要点速查", "html": table_html})

    return {
        "layout": layout,
        "kicker": f"WHIMNOTE · AI {kicker_suffix}",
        "tabs": tabs,
    }


def _mock_labeled_fields(messages: list[dict[str, Any]]) -> tuple[list[str], list[dict[str, Any]], list[str]]:
    """mock 模式下让用户标签也能进入对应字段，便于端到端验证标签链路。"""
    decisions: list[str] = []
    actions: list[dict[str, Any]] = []
    questions: list[str] = []
    for item in messages:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        labels = item.get("labels") or []
        if not text:
            continue
        if "decision" in labels and text[:100] not in decisions:
            decisions.append(text[:100])
        if "action" in labels and not any(a.get("task") == text[:100] for a in actions):
            actions.append({"task": text[:100], "owner": None, "due": None})
        if "question" in labels and text[:100] not in questions:
            questions.append(text[:100])
    return decisions, actions, questions


def _mock_response(task: str, payload: dict[str, Any]) -> dict[str, Any]:
    """离线/测试模式：确定性输出，保证流水线可端到端验证。"""
    if task == "analyze_image":
        name = str(payload.get("filename") or "").lower()
        source_hint = any(
            keyword in name
            for keyword in ("screenshot", "screen", "whiteboard", "chart", "diagram", "doc", "截图", "白板", "图表", "文档")
        )
        return {
            "description": "离线模式图片描述" if source_hint else "离线模式照片描述",
            "text": "离线模式图片文字" if source_hint else "",
            "image_type": "screenshot" if source_hint else "photo",
            "recommended_role": "source" if source_hint else "illustration",
            "caption": "离线模式界面截图图注" if source_hint else "离线模式照片图注",
            "reason": "mock 按文件名判断",
        }
    if task == "caption_image":
        name = str(payload.get("filename") or "").lower()
        source_hint = any(
            keyword in name
            for keyword in ("screenshot", "screen", "whiteboard", "chart", "diagram", "doc", "截图", "白板", "图表", "文档")
        )
        caption = "离线模式界面截图图注" if source_hint else "离线模式照片图注"
        return {"caption": caption}
    if task == "compose_document":
        return _mock_compose_document(payload)
    if task == "rolling_summary":
        messages = payload.get("new_messages") or []
        total = payload.get("total_messages") or 0
        seqs = [item.get("seq") for item in messages if isinstance(item.get("seq"), int)]
        points = [
            (item.get("text") or "").strip()[:80]
            for item in messages
            if (item.get("text") or "").strip()
        ][:5]
        decisions, actions, questions = _mock_labeled_fields(messages)
        return {
            "overview": f"离线模式总结：本次覆盖 {total} 条消息，新增 {len(messages)} 条。",
            "topics": [{"title": "讨论内容", "points": points or ["暂无新增要点"]}],
            "decisions": decisions,
            "action_items": actions,
            "open_questions": questions,
            "sources": seqs,
        }
    if task == "segment_summary":
        messages = payload.get("messages") or []
        segment = payload.get("segment") or {}
        seqs = [item.get("seq") for item in messages if isinstance(item.get("seq"), int)]
        points = [
            (item.get("text") or "").strip()[:80]
            for item in messages
            if (item.get("text") or "").strip()
        ][:8]
        decisions, actions, questions = _mock_labeled_fields(messages)
        labels_seen = sorted({label for item in messages for label in (item.get("labels") or [])})
        overview = (
            f"离线模式分段摘要：覆盖消息 #{segment.get('from_seq', '?')}-#{segment.get('to_seq', '?')}"
            f"（{len(messages)} 个片段）。"
        )
        if labels_seen:
            overview += f" 含用户标注：{', '.join(labels_seen)}。"
        return {
            "overview": overview,
            "topics": [{"title": "分段要点", "points": points or ["暂无要点"]}],
            "decisions": decisions,
            "action_items": actions,
            "open_questions": questions,
            "sources": seqs,
        }
    if task == "rollup_summary":
        segments = payload.get("segments") or []
        prev_summary = payload.get("prev_summary") or None
        partial = bool(payload.get("partial"))
        total = int(payload.get("total_messages") or 0)
        points: list[str] = []
        decisions: list[str] = []
        actions: list[dict[str, Any]] = []
        questions: list[str] = []
        sources: list[int] = []
        overviews: list[str] = []

        def merge_summary(summary: Any) -> None:
            if not isinstance(summary, dict):
                return
            for topic in summary.get("topics") or []:
                if isinstance(topic, dict):
                    for point in topic.get("points") or []:
                        text_point = str(point or "").strip()
                        if text_point and text_point not in points:
                            points.append(text_point[:120])
            for item in summary.get("decisions") or []:
                text_item = str(item or "").strip()
                if text_item and text_item not in decisions:
                    decisions.append(text_item)
            for item in summary.get("action_items") or []:
                if isinstance(item, dict) and str(item.get("task") or "").strip():
                    key = (str(item.get("task")), item.get("owner"), item.get("due"))
                    if not any((str(x.get("task")), x.get("owner"), x.get("due")) == key for x in actions):
                        actions.append({"task": str(item.get("task")), "owner": item.get("owner"), "due": item.get("due")})
            for item in summary.get("open_questions") or []:
                text_item = str(item or "").strip()
                if text_item and text_item not in questions:
                    questions.append(text_item)
            for seq in summary.get("sources") or []:
                if isinstance(seq, int) and seq not in sources:
                    sources.append(seq)
            overview_text = str(summary.get("overview") or "").strip()
            if overview_text:
                overviews.append(overview_text[:100])

        for segment in segments:
            if isinstance(segment, dict):
                summary = segment.get("summary") if isinstance(segment.get("summary"), dict) else segment
                merge_summary(summary)
        if not partial:
            merge_summary(prev_summary)
        if partial:
            overview = f"离线模式分段归并：合并 {len(segments)} 段，共 {total} 条消息。"
        else:
            overview = f"离线模式总结：本次覆盖 {total} 条消息，由 {len(segments)} 段分层归并。"
            if overviews:
                overview += " " + overviews[0][:60]
        if not points and overviews:
            points = overviews[:4]
        return {
            "overview": overview,
            "topics": [{"title": "讨论内容", "points": points or ["暂无新增要点"]}],
            "decisions": decisions,
            "action_items": actions,
            "open_questions": questions,
            "sources": sources,
        }
    if task == "session_checkpoint":
        summary = payload.get("summary") or {}
        session = payload.get("session") or {}
        recent = payload.get("recent_messages") or []
        goal = str(session.get("context") or session.get("title") or "继续记录").strip()[:200]
        decisions = [str(item) for item in (summary.get("decisions") or []) if str(item).strip()]
        actions = [item for item in (summary.get("action_items") or []) if isinstance(item, dict) and str(item.get("task") or "").strip()]
        questions = [str(item) for item in (summary.get("open_questions") or []) if str(item).strip()]
        in_progress = [str(item.get("task")) for item in actions]
        anchors = payload.get("anchors") or []
        critical: list[str] = []
        for anchor in anchors:
            if not isinstance(anchor, dict) or anchor.get("kind") == "message":
                continue
            text_anchor = f"{anchor.get('kind')}: {anchor.get('value')}"
            if text_anchor not in critical:
                critical.append(text_anchor)
        for item in recent[-2:]:
            text_recent = str(item.get("text") or "").strip()
            if text_recent and text_recent[:120] not in critical:
                critical.append(text_recent[:120])
        return {
            "goal": goal,
            "constraints": [],
            "progress": {"done": decisions, "in_progress": in_progress, "blocked": questions},
            "key_decisions": decisions,
            "next_steps": in_progress,
            "open_questions": questions,
            "critical_context": critical[:10],
            "sources": [seq for seq in (summary.get("sources") or []) if isinstance(seq, int)],
        }
    if task == "finalize_minutes":
        messages = payload.get("messages") or []
        seqs = [item.get("seq") for item in messages if isinstance(item.get("seq"), int)]
        points = [
            (item.get("text") or "").strip()[:100]
            for item in messages
            if (item.get("text") or "").strip()
        ][:8]
        return {
            "overview": f"离线模式定稿：共 {len(messages)} 条记录，已生成结构化纪要骨架。",
            "topics": [{"title": "记录要点", "points": points or ["暂无要点"]}],
            "decisions": [],
            "action_items": [],
            "open_questions": [],
            "sources": seqs,
        }
    return {"overview": "离线模式", "topics": [], "decisions": [], "action_items": [], "open_questions": []}

async def test_connection() -> dict:
    """设置页「测试连接」：用当前生效配置发一次最小请求。"""
    settings = get_settings()
    config = get_llm_config()
    if config.mock:
        return {"ok": True, "model": "mock", "latency_ms": 0}
    if not config.configured:
        return {"ok": False, "error": "LLM 配置不完整：请填写 Base URL、API Key 和模型名"}
    model = config.model_fast
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": "只输出 JSON：{\"ok\": true}"}, 
            {"role": "user", "content": "ping"},
        ],
        "temperature": 0,
        "max_tokens": 256,
    }
    started = time.time()
    try:
        data = await _post_chat(config, body, timeout_seconds=min(settings.llm_timeout_seconds, 60.0))
    except Exception as exc:  # noqa: BLE001 - 连接测试返回结构化错误
        err = _classify_exception(exc)
        latency = int((time.time() - started) * 1000)
        _record_call(
            "settings_test", model, {}, latency, "error", str(err),
            error_type=err.error_type, prompt_version="settings-test", attempts=1,
        )
        return {"ok": False, "model": model, "error": str(err), "error_type": err.error_type}
    latency = int((time.time() - started) * 1000)
    usage = data.get("usage") or {}
    _record_call("settings_test", model, usage, latency, "ok", prompt_version="settings-test", attempts=1)
    return {"ok": True, "model": data.get("model") or model, "latency_ms": latency}




# ===== v0.6 Agent Core：native function calling + JSON action 降级 =====
# 说明：以上旧逻辑（chat_json / test_connection 等）保持不变；以下为新增能力。

_TOOL_UNSUPPORTED_NEEDLES = ("tool", "function_call", "function calling", "function call", "function-calling", "工具")
_TOOL_UNSUPPORTED_WORDS = (
    "not support", "unsupported", "not supported", "does not support", "doesn't support",
    "not allowed", "unrecognized", "unknown", "invalid", "unexpected", "unavailable", "disabled",
    "不支持", "不可用", "未开启", "不允许",
)


def _looks_like_tools_unsupported(message: str) -> bool:
    """网关/模型对 tools/function calling 报 400 类错误时识别为 tools_unsupported，触发 JSON 协议降级。"""
    low = (message or "").lower()
    if not any(needle in low for needle in _TOOL_UNSUPPORTED_NEEDLES):
        return False
    return any(word in low for word in _TOOL_UNSUPPORTED_WORDS)


def _content_to_text(content: Any) -> str:
    """兼容 content 为字符串 / 多段内容数组（[{'type':'text','text':...}]）。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
                elif isinstance(text, dict) and isinstance(text.get("value"), str):
                    parts.append(text["value"])
        return "".join(parts)
    if isinstance(content, dict):
        return json.dumps(content, ensure_ascii=False)
    return str(content)


def _parse_tool_arguments(raw: Any) -> tuple[dict[str, Any], str | None]:
    """解析 tool_call.function.arguments：合法 JSON 对象 → dict；失败给空 dict 并返回错误说明。"""
    if raw is None or raw == "":
        return {}, None
    if isinstance(raw, dict):
        return raw, None
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}, None
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            return {}, f"arguments 不是合法 JSON（{exc.msg}）"
        if isinstance(parsed, dict):
            return parsed, None
        return {}, "arguments 必须是 JSON 对象"
    return {}, "arguments 类型异常（应为 JSON 对象字符串）"


def _normalize_tool_call(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    fn = raw.get("function") if isinstance(raw.get("function"), dict) else {}
    name = str(fn.get("name") or raw.get("name") or "").strip()
    if not name:
        return None
    raw_args = fn.get("arguments") if "arguments" in fn else raw.get("arguments")
    arguments, err = _parse_tool_arguments(raw_args)
    call: dict[str, Any] = {
        "id": str(raw.get("id") or f"call_{next_ulid()}"),
        "name": name,
        "arguments": arguments,
    }
    if err:
        call["arguments_error"] = err
        if isinstance(raw_args, str):
            call["raw_arguments"] = raw_args[:500]
    return call


def _normalize_native_response(data: dict[str, Any], fallback_model: str) -> dict[str, Any]:
    choices = data.get("choices") or []
    first = choices[0] if choices and isinstance(choices[0], dict) else {}
    message = first.get("message") if isinstance(first.get("message"), dict) else {}
    content = _content_to_text(message.get("content"))
    tool_calls: list[dict[str, Any]] = []
    raw_calls = message.get("tool_calls") or []
    if isinstance(raw_calls, list):
        for raw_call in raw_calls:
            normalized = _normalize_tool_call(raw_call)
            if normalized is not None:
                tool_calls.append(normalized)
    if not tool_calls:
        legacy = message.get("function_call")
        if isinstance(legacy, dict):
            normalized = _normalize_tool_call({"id": f"call_{next_ulid()}", "function": legacy})
            if normalized is not None:
                tool_calls.append(normalized)
    finish_reason = first.get("finish_reason") or ("tool_calls" if tool_calls else "stop")
    return {
        "content": content,
        "tool_calls": tool_calls,
        "finish_reason": str(finish_reason),
        "usage": data.get("usage") or {},
        "model": data.get("model") or fallback_model,
    }


async def _post_with_retry(
    config: Any,
    body: dict[str, Any],
    settings: Any,
    *,
    task: str,
    prompt_version: str | None,
    timeout_seconds: float | None,
) -> tuple[dict[str, Any], int, float]:
    """与 chat_json 相同的重试策略；返回 (data, attempts, started_at)。"""
    model = str(body.get("model") or "")
    max_attempts = 1 + max(0, int(settings.llm_max_retries))
    base_delay = max(0.05, float(settings.llm_retry_base_seconds))
    cap = max(base_delay, 8.0)
    timeout = float(timeout_seconds or settings.llm_timeout_seconds)
    for attempt in range(1, max_attempts + 1):
        started = time.time()
        try:
            data = await _post_chat(config, body, timeout_seconds=timeout)
            return data, attempt, started
        except Exception as exc:  # noqa: BLE001 - 统一分类后决定是否重试
            err = _classify_exception(exc)
            if err.error_type in ("bad_request", "provider_error", "http_error") and _looks_like_tools_unsupported(str(err)):
                err = LLMError(str(err), error_type="tools_unsupported", status_code=err.status_code, retryable=False, attempts=attempt)
            err.attempts = attempt
            latency = int((time.time() - started) * 1000)
            if err.retryable and attempt < max_attempts:
                wait = random.uniform(0, min(cap, base_delay * (2 ** (attempt - 1))))
                await asyncio.sleep(wait)
                continue
            _record_call(
                task, model, {}, latency, "error", str(err),
                error_type=err.error_type, prompt_version=prompt_version, attempts=attempt,
            )
            raise err from exc
    raise LLMError("LLM 调用失败：未获得响应", error_type="unknown")  # pragma: no cover


def _json_protocol_messages(messages: list[Any], tools: list[Any]) -> list[dict[str, Any]]:
    """把 native 风格的 messages 压平成普通 chat 能理解的格式，并追加 JSON action 协议说明。"""
    flattened: list[dict[str, Any]] = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user")
        content = _content_to_text(msg.get("content"))
        if role == "assistant":
            calls = msg.get("tool_calls") or []
            if isinstance(calls, list) and calls:
                parts: list[str] = []
                if content.strip():
                    parts.append(content.strip())
                for call in calls:
                    if not isinstance(call, dict):
                        continue
                    fn = call.get("function") if isinstance(call.get("function"), dict) else {}
                    args_raw = fn.get("arguments") if "arguments" in fn else call.get("arguments")
                    args_obj, _ = _parse_tool_arguments(args_raw)
                    parts.append(json.dumps({"action": "tool", "name": fn.get("name") or call.get("name") or "", "arguments": args_obj}, ensure_ascii=False))
                flattened.append({"role": "assistant", "content": "\n".join(parts)})
            else:
                flattened.append({"role": "assistant", "content": content})
        elif role == "tool":
            label = str(msg.get("name") or "")
            flattened.append({"role": "user", "content": f"【工具结果{f'（{label}）' if label else ''}】\n{content}"})
        elif role == "system":
            flattened.append({"role": "system", "content": content})
        else:
            flattened.append({"role": "user", "content": content})
    protocol_lines = [
        "【工具调用协议（必须遵守）】",
        "当前网关不支持原生 function calling。你只能输出一个 JSON 对象（不要 Markdown 代码块，不要输出多余文字），二选一：",
        '1) 调用工具：{"action":"tool","name":"<工具名>","arguments":{...}}',
        '2) 给出最终答复：{"action":"final","reply":"<给用户的 Markdown 文本>"}',
        "可用工具：",
    ]
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        params = fn.get("parameters") or {}
        try:
            params_text = json.dumps(params, ensure_ascii=False, separators=(",", ":"))
        except Exception:  # noqa: BLE001
            params_text = "{}"
        protocol_lines.append(f"- {name}：{str(fn.get('description') or '').strip()}；参数 Schema：{params_text[:1500]}")
    protocol_lines.append("每次只输出一个 JSON 对象；需要多个工具时，一次调用一个，收到工具结果后再决定下一步。arguments 必须是 JSON 对象。")
    protocol = "\n".join(protocol_lines)
    if flattened and flattened[0].get("role") == "system":
        flattened[0] = {"role": "system", "content": str(flattened[0].get("content") or "") + "\n\n" + protocol}
    else:
        flattened.insert(0, {"role": "system", "content": protocol})
    return flattened


def _parse_json_action_reply(content: str) -> dict[str, Any] | None:
    text = (content or "").strip()
    if not text:
        return None
    cleaned = text
    fence = re.search(r"```(?:json)?\s*(.*?)```", cleaned, re.S)
    if fence:
        cleaned = fence.group(1).strip()
    if not cleaned.startswith("{"):
        return None
    try:
        parsed = json.loads(cleaned)
    except (json.JSONDecodeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _parse_json_action_response(content: str) -> dict[str, Any]:
    """JSON action 协议 → 与 native 相同的标准化输出。无法识别为 JSON 时按最终文本处理。"""
    obj = _parse_json_action_reply(content)
    tool_calls: list[dict[str, Any]] = []
    reply_text = (content or "").strip()
    finish_reason = "stop"
    if isinstance(obj, dict):
        action = str(obj.get("action") or obj.get("type") or "").strip().lower()
        if action in ("tool", "tool_call", "call", "function"):
            fn = obj.get("function") if isinstance(obj.get("function"), dict) else {}
            name = str(obj.get("name") or obj.get("tool") or fn.get("name") or "").strip()
            raw_args = obj.get("arguments", obj.get("args", fn.get("arguments", {})))
            arguments, err = _parse_tool_arguments(raw_args)
            if name:
                call: dict[str, Any] = {"id": f"call_{next_ulid()}", "name": name, "arguments": arguments}
                if err:
                    call["arguments_error"] = err
                    if isinstance(raw_args, str):
                        call["raw_arguments"] = raw_args[:500]
                tool_calls = [call]
                reply_text = str(obj.get("content") or obj.get("message") or "")
                finish_reason = "tool_calls"
        elif action in ("final", "reply", "answer", "finish", "text"):
            value = obj.get("reply", obj.get("content", obj.get("answer", obj.get("text", ""))))
            reply_text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            finish_reason = "stop"
        elif isinstance(obj.get("reply"), str) and not action:
            reply_text = obj["reply"]
            finish_reason = "stop"
    return {"content": reply_text, "tool_calls": tool_calls, "finish_reason": finish_reason}


async def _chat_tools_json_protocol(
    messages: list[Any],
    tools: list[Any],
    settings: Any,
    config: Any,
    *,
    task: str,
    prompt_version: str | None,
    tier: str,
    max_tokens: int | None,
    timeout_seconds: float | None,
    temperature: float = 0.3,
) -> dict[str, Any]:
    model = model_for(tier)
    limit = max_tokens or settings.llm_max_tokens
    body = {
        "model": model,
        "messages": _json_protocol_messages(messages, tools),
        "temperature": temperature,
        "max_tokens": limit,
    }
    data, attempts, started = await _post_with_retry(
        config, body, settings, task=task, prompt_version=prompt_version, timeout_seconds=timeout_seconds,
    )
    latency = int((time.time() - started) * 1000)
    usage = data.get("usage") or {}
    choices = data.get("choices") or []
    message = (choices[0].get("message") if choices and isinstance(choices[0], dict) else None) or {}
    content = _content_to_text(message.get("content"))
    if not content.strip():
        _record_call(task, model_for(tier), usage, latency, "error", "empty content", error_type="empty", prompt_version=prompt_version, attempts=attempts)
        raise LLMError("模型返回空内容（若为推理模型，请调大 LLM_MAX_TOKENS）", error_type="empty", attempts=attempts)
    parsed = _parse_json_action_response(content)
    out = {
        "content": parsed["content"],
        "tool_calls": parsed["tool_calls"],
        "finish_reason": parsed["finish_reason"],
        "usage": usage,
        "model": data.get("model") or model,
    }
    _record_call(task, model, usage, latency, "ok", prompt_version=prompt_version, attempts=attempts)
    return out


def _mock_chat_tools(messages: list[Any], tools: list[Any]) -> dict[str, Any]:
    """LLM_MOCK=1 的确定性离线响应：不访问网络、不产生工具调用。"""
    last_user = ""
    for msg in reversed(messages or []):
        if isinstance(msg, dict) and msg.get("role") == "user":
            last_user = _content_to_text(msg.get("content")).strip()
            break
    preview = re.sub(r"\s+", " ", last_user)[:60]
    content = "（测试模式）离线 Mock 未调用真实模型。" + (f"已收到：{preview}" if preview else "请配置真实模型后再试。")
    return {
        "content": content,
        "tool_calls": [],
        "finish_reason": "stop",
        "usage": {"prompt_tokens": 0, "completion_tokens": 0},
        "model": "mock",
    }


async def chat_tools(
    messages: list[Any],
    tools: list[Any] | None = None,
    *,
    task: str = "agent_turn",
    prompt_version: str | None = None,
    tier: str = "strong",
    max_tokens: int | None = None,
    timeout_seconds: float | None = None,
) -> dict[str, Any]:
    """OpenAI 兼容工具调用：返回 {content, tool_calls:[{id,name,arguments}], finish_reason, usage, model}。

    - 复用 _post_chat / 错误分类 / 重试 / llm_call 记录（task / prompt_version / attempts）；
    - 仅重试 retryable 错误；400 且与 tools/function calling 有关 → LLMError(error_type='tools_unsupported') 不重试；
    - LLM_TOOL_PROTOCOL=auto（默认）先 native，遇 tools_unsupported 自动切 JSON action 协议重试一次；
      native 强制；json 直接用无 tools 的 JSON action 协议；
    - LLM_MOCK=1 返回确定性 mock（不访问网络）。
    """
    settings = get_settings()
    config = get_llm_config()
    if config.mock:
        return _mock_chat_tools(messages, list(tools or []))
    if not config.configured:
        raise LLMError(
            "LLM 未配置：请在前端「设置 → 大模型」中填写 Base URL / API Key / 模型",
            error_type="config",
            retryable=False,
        )
    tool_list: list[Any] = []
    for tool in tools or []:
        if isinstance(tool, dict):
            if tool.get("type") == "function" and isinstance(tool.get("function"), dict):
                tool_list.append(tool)
            elif tool.get("name"):
                tool_list.append({"type": "function", "function": {"name": tool.get("name"), "description": tool.get("description", ""), "parameters": tool.get("parameters") or {"type": "object", "properties": {}}}})
    protocol = str(getattr(settings, "llm_tool_protocol", "auto") or "auto").strip().lower()
    if protocol not in ("auto", "native", "json"):
        protocol = "auto"
    if protocol == "json" and tool_list:
        return await _chat_tools_json_protocol(
            messages, tool_list, settings, config, task=task, prompt_version=prompt_version,
            tier=tier, max_tokens=max_tokens, timeout_seconds=timeout_seconds,
        )
    model = model_for(tier)
    limit = max_tokens or settings.llm_max_tokens
    body: dict[str, Any] = {"model": model, "messages": messages, "temperature": 0.3, "max_tokens": limit}
    if tool_list:
        body["tools"] = tool_list
        body["tool_choice"] = "auto"
    try:
        data, attempts, started = await _post_with_retry(
            config, body, settings, task=task, prompt_version=prompt_version, timeout_seconds=timeout_seconds,
        )
    except LLMError as exc:
        if exc.error_type == "tools_unsupported" and protocol == "auto" and tool_list:
            # 协议降级：无 tools 的 JSON action 协议（同一个 tool registry）。
            return await _chat_tools_json_protocol(
                messages, tool_list, settings, config, task=task, prompt_version=prompt_version,
                tier=tier, max_tokens=max_tokens, timeout_seconds=timeout_seconds,
            )
        raise
    latency = int((time.time() - started) * 1000)
    usage = data.get("usage") or {}
    result = _normalize_native_response(data, model)
    if not result["content"].strip() and not result["tool_calls"]:
        _record_call(task, model, usage, latency, "error", "empty content", error_type="empty", prompt_version=prompt_version, attempts=attempts)
        raise LLMError("模型返回空内容（若为推理模型，请调大 LLM_MAX_TOKENS）", error_type="empty", attempts=attempts)
    _record_call(task, model, usage, latency, "ok", prompt_version=prompt_version, attempts=attempts)
    return result

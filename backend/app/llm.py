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
"""AI 文档编排：让大模型在安全组件库内生成多标签页 HTML 片段，由 WhimNote 负责外壳、图片、交互与原始记录。"""

import html as html_lib
import json
import re
from html.parser import HTMLParser
from typing import Any

from . import document_data
from .config import get_settings
from .db import get_owner_id, now, write_tx
from .llm import LLMError, chat_json, model_for
from .prompts import load_prompt

COMPOSE_TASK = "compose_document"
COMPOSE_PROMPT_VERSION = "ai-html-v3"
MAX_TABS = 2
MAX_FRAGMENT_CHARS = 80000


class ComposeError(RuntimeError):
    """AI 排版失败（模型未配置/返回非法/超时等），调用方应提示并回退到标准排版。"""


LAYOUT_LABELS = {
    "tutorial": "教程",
    "meeting": "会议纪要",
    "report": "报告",
    "review": "复盘",
    "guide": "指南",
    "checklist": "清单",
    "custom": "自定义",
}

_ALLOWED_TAGS = {
    "section", "article", "div", "span", "h2", "h3", "h4", "p",
    "ul", "ol", "li", "strong", "em", "b", "i", "code", "pre",
    "blockquote", "table", "thead", "tbody", "tr", "th", "td",
    "details", "summary", "figure", "br", "hr", "dl", "dt", "dd",
    "small", "mark",
}
_VOID_TAGS = {"br", "hr"}
_RAW_SKIP_TAGS = {
    "script", "style", "iframe", "object", "embed", "svg", "math",
    "template", "noscript", "textarea", "title", "head",
}
_ALLOWED_CLASSES = {
    # 章节 / 文字
    "section", "ai-lead", "ai-muted", "ai-kicker", "ai-stack",
    # 网格与卡片
    "ai-grid", "ai-card", "is-accent", "is-warm", "is-muted",
    # 提示框
    "ai-callout", "ai-callout-title", "ai-callout-body", "is-info", "is-warn", "is-ok",
    # 步骤 / 清单
    "ai-steps", "ai-step", "ai-step-no", "ai-step-body", "ai-step-title", "ai-step-text",
    "ai-checklist",
    # 表格
    "ai-table-wrap", "ai-table",
    # 标签 / 指标 / 时间线 / 引用
    "ai-tags", "ai-tag", "ai-badge", "ai-quote", "ai-divider",
    "ai-metrics", "ai-metric", "ai-metric-value", "ai-metric-label",
    "ai-timeline", "ai-timeline-item", "ai-timeline-time", "ai-timeline-body",
    "ai-kv", "ai-kv-row", "ai-kv-key", "ai-kv-val",
    # 配图容器与旧版内容组件（Mock/兼容）
    "figures", "figure", "topics", "topic-card", "topic-head", "topic-no",
    "points", "point-row", "point-dot", "point-text",
}


def _plain_text(value: Any, max_len: int) -> str:
    text = str(value or "")
    text = re.sub(r"<[^>]*>", "", text)
    text = html_lib.unescape(text)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_len]


def _clean_class(value: str | None) -> str:
    tokens: list[str] = []
    for token in str(value or "").split():
        token = token.strip()
        if token in _ALLOWED_CLASSES and token not in tokens:
            tokens.append(token)
    return " ".join(tokens[:8])


class _Sanitizer(HTMLParser):
    """白名单清洗 LLM 生成的 HTML 片段：不允许脚本/样式/图片/外链/内联样式/事件属性。"""

    def __init__(self, max_figure_no: int, max_chars: int = MAX_FRAGMENT_CHARS):
        super().__init__(convert_charrefs=True)
        self.max_figure_no = max_figure_no
        self.max_chars = max_chars
        self.out: list[str] = []
        self.stack: list[str] = []
        self.raw_skip: str | None = None
        self.raw_depth = 0
        self.fig_skip = 0
        self.length = 0

    def _emit(self, chunk: str) -> None:
        if not chunk:
            return
        self.length += len(chunk)
        if self.length > self.max_chars:
            raise ComposeError("AI 返回的 HTML 片段过长")
        self.out.append(chunk)

    def _attrs(self, tag: str, attrs: list[tuple[str, str | None]]) -> str:
        cleaned: list[str] = []
        for name, value in attrs:
            name = (name or "").lower()
            raw_value = value or ""
            if name == "class":
                classes = _clean_class(raw_value)
                if classes:
                    cleaned.append(f"class=\"{classes}\"")
            elif name == "data-fig" and tag == "figure":
                digits = re.sub(r"[^0-9]", "", raw_value)[:3]
                if digits and 1 <= int(digits) <= self.max_figure_no:
                    cleaned.append(f"data-fig=\"{int(digits)}\"")
            elif name in ("colspan", "rowspan") and tag in ("th", "td"):
                digits = re.sub(r"[^0-9]", "", raw_value)[:2]
                if digits and 1 <= int(digits) <= 8:
                    cleaned.append(f"{name}=\"{int(digits)}\"")
            elif name == "open" and tag == "details":
                cleaned.append("open")
        return (" " + " ".join(cleaned)) if cleaned else ""

    def _figure_number(self, attrs: list[tuple[str, str | None]]) -> int | None:
        for name, value in attrs:
            if (name or "").lower() == "data-fig":
                digits = re.sub(r"[^0-9]", "", value or "")[:3]
                if digits and 1 <= int(digits) <= self.max_figure_no:
                    return int(digits)
        return None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self.raw_skip:
            if tag == self.raw_skip:
                self.raw_depth += 1
            return
        if self.fig_skip:
            if tag == "figure":
                self.fig_skip += 1
            return
        if tag in _RAW_SKIP_TAGS:
            self.raw_skip = tag
            self.raw_depth = 1
            return
        if tag == "figure":
            number = self._figure_number(attrs)
            if number is None:
                self.raw_skip = "figure"
                self.raw_depth = 1
                return
            self._emit(f"<figure data-fig=\"{number}\"></figure>")
            self.fig_skip = 1
            return
        if tag not in _ALLOWED_TAGS:
            return
        if tag in _VOID_TAGS:
            self._emit(f"<{tag}{self._attrs(tag, attrs)}>")
            return
        self._emit(f"<{tag}{self._attrs(tag, attrs)}>")
        self.stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self.raw_skip or self.fig_skip:
            return
        if tag in _RAW_SKIP_TAGS:
            return
        if tag == "figure":
            number = self._figure_number(attrs)
            if number is not None:
                self._emit(f"<figure data-fig=\"{number}\"></figure>")
            return
        if tag not in _ALLOWED_TAGS:
            return
        attrs_html = self._attrs(tag, attrs)
        if tag in _VOID_TAGS:
            self._emit(f"<{tag}{attrs_html}>")
        else:
            self._emit(f"<{tag}{attrs_html}></{tag}>")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self.raw_skip:
            if tag == self.raw_skip:
                self.raw_depth -= 1
                if self.raw_depth <= 0:
                    self.raw_skip = None
                    self.raw_depth = 0
            return
        if self.fig_skip:
            if tag == "figure":
                self.fig_skip -= 1
            return
        if tag in _VOID_TAGS or tag not in self.stack:
            return
        while self.stack:
            open_tag = self.stack.pop()
            self._emit(f"</{open_tag}>")
            if open_tag == tag:
                break

    def handle_data(self, data: str) -> None:
        if self.raw_skip or self.fig_skip:
            return
        self._emit(html_lib.escape(data, quote=False))

    def handle_comment(self, data: str) -> None:
        return

    def handle_decl(self, decl: str) -> None:
        return

    def handle_pi(self, data: str) -> None:
        return

    def finish(self) -> str:
        while self.stack:
            self._emit(f"</{self.stack.pop()}>")
        return "".join(self.out)


def sanitize_fragment(fragment: str, max_figure_no: int) -> str:
    parser = _Sanitizer(max_figure_no=max_figure_no)
    parser.feed(fragment or "")
    parser.close()
    return parser.finish()


def _has_visible_content(fragment: str) -> bool:
    if "<figure data-fig=" in fragment:
        return True
    text = re.sub(r"<[^>]+>", "", fragment)
    return bool(text.strip())


def normalize_composition(raw: Any, max_figure_no: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ComposeError("模型返回的排版结果不是 JSON 对象")
    layout = str(raw.get("layout") or "custom").strip().lower()
    if layout not in LAYOUT_LABELS:
        layout = "custom"
    kicker = _plain_text(raw.get("kicker"), 48)
    if not kicker:
        kicker = "WHIMNOTE · AI 排版"
    elif not kicker.upper().startswith("WHIMNOTE"):
        kicker = f"WHIMNOTE · {kicker}"[:48]

    raw_tabs = raw.get("tabs")
    tabs: list[dict[str, str]] = []
    seen_labels: set[str] = set()
    if isinstance(raw_tabs, list):
        for item in raw_tabs:
            if len(tabs) >= MAX_TABS:
                break
            if not isinstance(item, dict):
                continue
            label = _plain_text(item.get("label"), 12) or f"标签 {len(tabs) + 1}"
            if label in seen_labels:
                suffix = 2
                while f"{label} {suffix}" in seen_labels:
                    suffix += 1
                label = f"{label} {suffix}"
            fragment = item.get("html")
            if not isinstance(fragment, str):
                continue
            cleaned = sanitize_fragment(fragment, max_figure_no)
            if not _has_visible_content(cleaned):
                continue
            seen_labels.add(label)
            tabs.append({"label": label, "html": cleaned})
    if not tabs:
        raise ComposeError("模型未返回可用的排版内容")
    return {
        "layout": layout,
        "layout_label": LAYOUT_LABELS[layout],
        "kicker": kicker,
        "tabs": tabs,
    }


def _layout_hint(title: str, context: str, topics: list[dict[str, Any]]) -> str:
    text = " ".join([title, context] + [str(t.get("title") or "") for t in topics] + [
        str(point) for t in topics for point in (t.get("points") or []) if isinstance(point, str)
    ])
    lowered = text.lower()
    if any(word in text for word in ("教程", "步骤", "操作", "配置", "安装", "上手", "流程")) or any(
        word in lowered for word in ("tutorial", "how to", "setup", "guide", "step")
    ):
        return "tutorial"
    if any(word in text for word in ("复盘", "回顾", "反思")):
        return "review"
    if any(word in text for word in ("会议", "讨论", "评审", "周会", "例会", "同步")):
        return "meeting"
    if any(word in text for word in ("报告", "调研", "分析", "研究", "方案")):
        return "report"
    if any(word in text for word in ("手册", "指南", "检查", "清单")):
        return "guide"
    return "custom"


def build_payload(context: dict[str, Any]) -> dict[str, Any]:
    session = context["session"]
    content = context["content"]
    topics = context["topics"]
    figures = context["figures"]
    raw_messages = context["raw_messages"]
    title = str(session.get("title") or "")
    context_text = str(session.get("context_text") or "")
    status_label = "已归档" if session.get("status") == "archived" else "记录中"

    figure_payload: list[dict[str, Any]] = []
    for entry in figures:
        topic_index = entry.get("topic_index")
        point_index = entry.get("point_index")
        suggested_topic = ""
        suggested_point = ""
        if isinstance(topic_index, int) and 0 <= topic_index < len(topics):
            suggested_topic = str(topics[topic_index].get("title") or "")
            points = topics[topic_index].get("points") or []
            if isinstance(point_index, int) and 0 <= point_index < len(points):
                suggested_point = str(points[point_index])
        figure_payload.append({
            "figure_no": entry.get("figure_no"),
            "filename": entry.get("filename"),
            "caption": entry.get("caption"),
            "context": entry.get("context"),
            "seq": entry.get("seq"),
            "topic_index": topic_index,
            "point_index": point_index,
            "suggested_topic": suggested_topic,
            "suggested_point": suggested_point,
        })

    # 原始记录只作为编排时的上下文，控制总量避免超长；导出时会自动完整附上。
    raw_payload: list[dict[str, Any]] = []
    budget = 14000
    omitted = 0
    for message in raw_messages:
        text = str(message.get("text") or "")
        piece = text[:1200] + ("…" if len(text) > 1200 else "")
        attachments = [
            {
                "name": att.get("filename"),
                "role": att.get("role"),
                "caption": att.get("caption") or "",
                "figure_no": att.get("figure_no"),
            }
            for att in (message.get("attachments") or [])
        ]
        cost = len(piece) + 80 + 40 * len(attachments)
        if budget - cost < 0:
            omitted += 1
            continue
        budget -= cost
        raw_payload.append({
            "seq": message.get("seq"),
            "kind": message.get("kind"),
            "text": piece,
            "attachments": attachments,
        })

    return {
        "session": {
            "title": title,
            "context": context_text or None,
            "status": status_label,
            "record_count": int(session.get("head_seq") or 0),
        },
        "layout_hint": _layout_hint(title, context_text, topics),
        "summary": content,
        "figures": figure_payload,
        "raw_messages": raw_payload,
        "raw_messages_omitted": omitted,
        "available_layouts": list(LAYOUT_LABELS.keys()),
    }


_COMPOSE_SYSTEM = load_prompt("ai_compose_system")

_COMPACT_RETRY_NOTE = "\n" + load_prompt("ai_compose_retry_note")

def _cached_blueprint(row: dict[str, Any] | None, artifact_id: str, head_seq: int) -> dict[str, Any] | None:
    if not row:
        return None
    if row.get("artifact_id") != artifact_id or int(row.get("head_seq") or 0) != head_seq:
        return None
    if row.get("prompt_version") != COMPOSE_PROMPT_VERSION:
        return None
    try:
        tabs = json.loads(row.get("tabs_json") or "[]")
    except json.JSONDecodeError:
        return None
    if not isinstance(tabs, list) or not tabs:
        return None
    layout = str(row.get("layout") or "custom")
    return {
        "layout": layout,
        "layout_label": LAYOUT_LABELS.get(layout, LAYOUT_LABELS["custom"]),
        "kicker": str(row.get("kicker") or "WHIMNOTE · AI 排版"),
        "tabs": tabs,
        "artifact_id": artifact_id,
        "head_seq": head_seq,
        "prompt_version": row.get("prompt_version"),
        "model": row.get("model"),
        "created_at": row.get("created_at"),
        "cached": True,
    }


async def ensure_document(session_id: str, force: bool = False) -> dict[str, Any]:
    """返回当前总结对应的 AI 排版蓝图；已缓存且未过期则复用，否则调用大模型生成并缓存。"""
    context = document_data.load_document_context(session_id, with_data_url=False)
    if context is None:
        raise ComposeError("纪要不存在")
    artifact = context["artifact"]
    if artifact is None:
        raise ComposeError("还没有可排版的总结，请先点击「手动总结」或等待自动总结")
    artifact_id = str(artifact["id"])
    head_seq = int(context["session"].get("head_seq") or 0)
    if not force:
        cached = _cached_blueprint(context.get("ai_document_row"), artifact_id, head_seq)
        if cached is not None:
            return cached

    payload = build_payload(context)
    settings = get_settings()
    max_figure_no = len(context["figures"])

    async def request_composition(compact: bool) -> dict[str, Any]:
        system = _COMPOSE_SYSTEM + (_COMPACT_RETRY_NOTE if compact else "")
        return await chat_json(
            COMPOSE_TASK,
            system,
            payload,
            tier="strong",
            max_tokens=settings.llm_compose_max_tokens,
            temperature=0.2,
            timeout_seconds=settings.llm_compose_timeout_seconds,
            prompt_version=COMPOSE_PROMPT_VERSION,
        )

    try:
        raw = await request_composition(False)
        composed = normalize_composition(raw, max_figure_no=max_figure_no)
    except (LLMError, ComposeError) as first_error:
        message = str(first_error)
        # 输出过长被截断/JSON 不完整时，用精简提示重试一次；网络/未配置类错误不重试。
        retryable = isinstance(first_error, ComposeError) or any(
            token in message for token in ("JSON", "模型未返回", "空内容", "不是对象")
        )
        if not retryable:
            raise ComposeError(message) from first_error
        try:
            raw = await request_composition(True)
            composed = normalize_composition(raw, max_figure_no=max_figure_no)
        except (LLMError, ComposeError) as second_error:
            raise ComposeError(str(second_error)) from second_error
    model = model_for("strong")
    timestamp = now()
    with write_tx() as conn:
        conn.execute(
            "INSERT INTO ai_document (session_id, owner_id, artifact_id, head_seq, prompt_version, layout, kicker, tabs_json, model, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(session_id) DO UPDATE SET artifact_id = excluded.artifact_id, head_seq = excluded.head_seq, "
            "prompt_version = excluded.prompt_version, layout = excluded.layout, kicker = excluded.kicker, "
            "tabs_json = excluded.tabs_json, model = excluded.model, created_at = excluded.created_at, updated_at = excluded.updated_at",
            (
                session_id, get_owner_id(), artifact_id, head_seq, COMPOSE_PROMPT_VERSION,
                composed["layout"], composed["kicker"], json.dumps(composed["tabs"], ensure_ascii=False),
                model, timestamp, timestamp,
            ),
        )
    return {
        **composed,
        "artifact_id": artifact_id,
        "head_seq": head_seq,
        "prompt_version": COMPOSE_PROMPT_VERSION,
        "model": model,
        "created_at": timestamp,
        "cached": False,
    }
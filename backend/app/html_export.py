import html
import re
import time
from typing import Any

from .labels import LABEL_BY_VALUE

_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_RE = re.compile(r"[A-Za-z0-9]{2,}")
_STOP_BIGRAMS = {
    "的是", "这是", "一个", "我们", "可以", "以及", "进行", "通过", "如果",
    "需要", "已经", "目前", "当前", "然后", "这个", "那个", "一些", "没有",
    "不是", "就是", "还是", "图片", "显示", "关于", "其中",
}


def _fmt(ts: int | None) -> str:
    if not ts:
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def _fmt_time(ts: int | None) -> str:
    if not ts:
        return ""
    return time.strftime("%H:%M", time.localtime(ts))


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _fmt_size(size: Any) -> str:
    try:
        value = float(size or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value >= 1024 * 1024:
        return f"{value / 1024 / 1024:.1f} MB"
    if value >= 1024:
        return f"{value / 1024:.0f} KB"
    return f"{int(value)} B"


def _list_items(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    result: list[str] = []
    for item in values:
        if isinstance(item, str) and item.strip():
            result.append(item.strip())
        elif isinstance(item, dict):
            text = item.get("text") or item.get("decision") or item.get("question")
            if isinstance(text, str) and text.strip():
                result.append(text.strip())
    return result


def _tokens(text: str) -> set[str]:
    lowered = (text or "").lower()
    result: set[str] = set()
    for run in _CJK_RE.findall(lowered):
        if len(run) == 1:
            result.add(run)
            continue
        for index in range(len(run) - 1):
            bigram = run[index:index + 2]
            if bigram not in _STOP_BIGRAMS:
                result.add(bigram)
    for word in _ASCII_RE.findall(lowered):
        result.add(word)
    return result


def _first_sentence(text: str) -> str:
    for line in (text or "").splitlines():
        piece = line.strip()
        if not piece:
            continue
        for sep in ("。", "；", ";"):
            if sep in piece:
                piece = piece.split(sep, 1)[0]
        piece = piece.strip(" ，,、")
        if piece:
            return piece
    return ""


def caption_for(item: dict[str, Any]) -> str:
    caption = str(item.get("caption") or "").strip()
    if caption:
        return caption
    description = _first_sentence(str(item.get("description") or ""))
    if description:
        return description[:32]
    context = str(item.get("context") or "").strip()
    if context:
        return context[:32]
    filename = str(item.get("filename") or "").strip()
    if filename:
        return filename.rsplit(".", 1)[0][:32]
    return "配图"


def _topic_parts(topic: dict[str, Any]) -> tuple[str, list[str]]:
    title = str(topic.get("title") or "议题").strip()
    points: list[str] = []
    raw_points = topic.get("points")
    if isinstance(raw_points, list):
        for point in raw_points:
            if isinstance(point, str) and point.strip():
                points.append(point.strip())
    return title, points


def _match_score(item: dict[str, Any], topic: dict[str, Any]) -> float:
    """用随图文字 + 图注与议题标题/要点做词面匹配，决定图片放在哪个议题下。"""
    title, points = _topic_parts(topic)
    title_tokens = _tokens(title)
    point_tokens: set[str] = set()
    for point in points:
        point_tokens |= _tokens(point)

    score = 0.0
    context = str(item.get("context") or "").strip()
    if context:
        context_tokens = _tokens(context)
        if len(context) >= 2 and (context in title or any(context in point for point in points)):
            score += 8
        score += 3 * (2 * len(context_tokens & title_tokens) + len(context_tokens & point_tokens))

    caption_text = " ".join(
        part for part in (str(item.get("caption") or "").strip(), _first_sentence(str(item.get("description") or ""))) if part
    )
    if caption_text:
        caption_tokens = _tokens(caption_text)
        score += 2 * len(caption_tokens & title_tokens) + len(caption_tokens & point_tokens)
    return score


def _match_point_score(item: dict[str, Any], point: str) -> float:
    """插图与单个要点的匹配：能落到具体步骤/要点时，图就插在该要点之后。"""
    point_tokens = _tokens(point)
    score = 0.0
    context = str(item.get("context") or "").strip()
    if context:
        context_tokens = _tokens(context)
        if len(context) >= 2 and context in point:
            score += 8
        score += 3 * len(context_tokens & point_tokens)
    caption_text = " ".join(
        part for part in (str(item.get("caption") or "").strip(), _first_sentence(str(item.get("description") or ""))) if part
    )
    if caption_text:
        score += len(_tokens(caption_text) & point_tokens)
    return score


def plan_illustrations(
    topics: list[dict[str, Any]],
    items: list[dict[str, Any]],
) -> tuple[dict[int, list[dict[str, Any]]], list[dict[str, Any]]]:
    """把插图匹配到议题/要点并统一编号；返回 (按议题分组的图, 未匹配的图)。

    导出的 HTML 与右侧预览共用这套排布逻辑，保证所见即所得。
    """
    figure_items = [dict(item) for item in items if isinstance(item, dict)]
    figures_by_topic: dict[int, list[dict[str, Any]]] = {}
    unmatched: list[dict[str, Any]] = []
    if topics:
        for item in figure_items:
            best_index = -1
            best_score = 0.0
            for index, topic in enumerate(topics):
                score = _match_score(item, topic)
                if score > best_score:
                    best_score = score
                    best_index = index
            if best_index >= 0 and best_score >= 4:
                figures_by_topic.setdefault(best_index, []).append(item)
            else:
                unmatched.append(item)
        for index, topic_items in figures_by_topic.items():
            _, points = _topic_parts(topics[index])
            for item in topic_items:
                best_point = None
                best_point_score = 0.0
                for point_index, point in enumerate(points):
                    score = _match_point_score(item, point)
                    if score > best_point_score:
                        best_point_score = score
                        best_point = point_index
                item["_point"] = best_point if (best_point is not None and best_point_score >= 4) else None
    else:
        unmatched = figure_items

    figure_no = 0
    for index in range(len(topics)):
        items_in_topic = figures_by_topic.get(index, [])
        _, points = _topic_parts(topics[index]) if isinstance(topics[index], dict) else ("", [])
        for point_index in range(len(points)):
            for item in items_in_topic:
                if item.get("_point") == point_index:
                    figure_no += 1
                    item["figure_no"] = figure_no
        for item in items_in_topic:
            if item.get("_point") is None:
                figure_no += 1
                item["figure_no"] = figure_no
    for item in unmatched:
        figure_no += 1
        item["figure_no"] = figure_no
    return figures_by_topic, unmatched


def ordered_figures(
    topics: list[dict[str, Any]],
    figures_by_topic: dict[int, list[dict[str, Any]]],
    unmatched: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """按最终出现顺序展开插图（含所属议题/要点，供前端预览定位）。"""
    result: list[dict[str, Any]] = []

    def meta(item: dict[str, Any], topic_index: int | None, point_index: int | None) -> dict[str, Any]:
        return {
            "attachment_id": item.get("attachment_id") or item.get("id"),
            "filename": str(item.get("filename") or ""),
            "caption": caption_for(item),
            "context": str(item.get("context") or ""),
            "seq": int(item.get("seq") or 0),
            "time": int(item.get("time") or 0),
            "figure_no": int(item.get("figure_no") or 0),
            "topic_index": topic_index,
            "point_index": point_index,
        }

    for index, topic in enumerate(topics):
        items_in_topic = figures_by_topic.get(index, [])
        _, points = _topic_parts(topic) if isinstance(topic, dict) else ("", [])
        for point_index in range(len(points)):
            for item in items_in_topic:
                if item.get("_point") == point_index:
                    result.append(meta(item, index, point_index))
        for item in items_in_topic:
            if item.get("_point") is None:
                result.append(meta(item, index, None))
    for item in unmatched:
        result.append(meta(item, None, None))
    result.sort(key=lambda entry: int(entry.get("figure_no") or 0))
    return result


def _fig_meta(item: dict[str, Any], caption: str) -> str:
    context = str(item.get("context") or "").strip()
    meta_parts: list[str] = []
    if context and context != caption and context not in caption:
        meta_parts.append(f"<span class=\"fig-context\">对应记录：{_e(context[:80])}</span>")
    source_bits: list[str] = []
    seq = item.get("seq")
    if isinstance(seq, int) and seq > 0:
        source_bits.append(f"消息 #{seq}")
    when = _fmt_time(item.get("time"))
    if when:
        source_bits.append(when)
    if source_bits:
        meta_parts.append(f"<span class=\"fig-source\">{_e(' · '.join(source_bits))}</span>")
    return f"<div class=\"fig-meta\">{''.join(meta_parts)}</div>" if meta_parts else ""


def _render_figure(item: dict[str, Any]) -> str:
    number = int(item.get("figure_no") or 0)
    caption = caption_for(item)
    filename = str(item.get("filename") or "").strip()
    title_attr = f" title=\"{_e(filename)}\"" if filename else ""
    data_url = str(item.get("data_url") or "")
    return (
        f"<figure class=\"figure\" id=\"fig-{number}\">"
        f"<div class=\"figure-media\"><img id=\"fig-img-{number}\" class=\"zoomable\" src=\"{data_url}\" alt=\"{_e(caption)}\" data-caption=\"图 {number} · {_e(caption)}\"{title_attr} loading=\"lazy\"></div>"
        "<figcaption>"
        f"<div class=\"fig-title\"><span class=\"fig-no\">图 {number}</span><span class=\"fig-caption\">{_e(caption)}</span></div>"
        f"{_fig_meta(item, caption)}</figcaption></figure>"
    )


def _render_figures(items: list[dict[str, Any]]) -> str:
    if not items:
        return ""
    ordered = sorted(items, key=lambda entry: int(entry.get("figure_no") or 0))
    return "<div class=\"figures\">" + "".join(_render_figure(item) for item in ordered) + "</div>"


def _render_topics(topics: list[dict[str, Any]], figures_by_topic: dict[int, list[dict[str, Any]]]) -> str:
    if not topics:
        return ""
    blocks = ["<section class=\"section\"><h2>议题与要点</h2><div class=\"topics\">"]
    for index, topic in enumerate(topics):
        if not isinstance(topic, dict):
            continue
        title, points = _topic_parts(topic)
        items = sorted(figures_by_topic.get(index, []), key=lambda entry: int(entry.get("figure_no") or 0))
        blocks.append("<article class=\"topic-card\">")
        blocks.append(
            f"<div class=\"topic-head\"><span class=\"topic-no\">{index + 1:02d}</span><h3>{_e(title)}</h3></div>"
        )
        if points:
            blocks.append("<div class=\"points\">")
            for point_index, point in enumerate(points):
                point_figures = [item for item in items if item.get("_point") == point_index]
                blocks.append(
                    f"<div class=\"point-row\"><span class=\"point-dot\"></span><span class=\"point-text\">{_e(point)}</span></div>"
                )
                blocks.append(_render_figures(point_figures))
            extra_figures = [item for item in items if item.get("_point") is None]
            blocks.append(_render_figures(extra_figures))
            blocks.append("</div>")
        else:
            blocks.append(_render_figures(items))
        blocks.append("</article>")
    blocks.append("</div></section>")
    return "".join(blocks)


def _render_gallery(figures: list[dict[str, Any]], target_tab_for: Any = None) -> str:
    if not figures:
        return "<p class=\"empty-note\">本场纪要还没有插图。发送图片时选择「纪要插图」或自动判断即可出现在这里。</p>"
    cards: list[str] = []
    for item in sorted(figures, key=lambda entry: int(entry.get("figure_no") or 0)):
        number = int(item.get("figure_no") or 0)
        caption = caption_for(item)
        goto_tab = target_tab_for(number) if target_tab_for else "minutes"
        cards.append(
            f"<figure class=\"gallery-card\">"
            f"<div class=\"gallery-media\"><img class=\"zoomable\" data-clone=\"fig-img-{number}\" alt=\"{_e(caption)}\" data-caption=\"图 {number} · {_e(caption)}\" loading=\"lazy\"></div>"
            "<figcaption>"
            f"<div class=\"fig-title\"><span class=\"fig-no\">图 {number}</span><span class=\"fig-caption\">{_e(caption)}</span></div>"
            f"{_fig_meta(item, caption)}"
            f"<div class=\"gallery-actions\"><a class=\"fig-link\" href=\"#fig-{number}\" data-goto-tab=\"{_e(goto_tab)}\" data-target=\"fig-{number}\">在纪要中查看 →</a></div>"
            "</figcaption></figure>"
        )
    return "<div class=\"gallery-grid\">" + "".join(cards) + "</div>"


def _role_chip(role: str, is_image: bool) -> str:
    if not is_image:
        return "<span class=\"role-chip\">附件</span>"
    if role == "source":
        return "<span class=\"role-chip is-source\">内容源</span>"
    return "<span class=\"role-chip is-illustration\">插图</span>"


def _render_raw_attachment(att: dict[str, Any], target_tab_for: Any = None) -> str:
    mime = str(att.get("mime") or "")
    is_image = mime.startswith("image/")
    filename = str(att.get("filename") or "").strip()
    role = str(att.get("role") or "")
    caption = str(att.get("caption") or "").strip()
    figure_no = att.get("figure_no")
    if is_image:
        parts = ["<div class=\"raw-image\">"]
        if figure_no:
            number = int(figure_no)
            target_caption = caption or filename or f"图 {number}"
            parts.append(
                f"<img class=\"raw-thumb zoomable\" data-clone=\"fig-img-{number}\" alt=\"{_e(target_caption)}\" data-caption=\"图 {number} · {_e(target_caption)}\" loading=\"lazy\">"
            )
        elif att.get("data_url"):
            target_caption = caption or filename or "原始图片"
            parts.append(
                f"<img class=\"raw-thumb zoomable\" src=\"{att['data_url']}\" alt=\"{_e(target_caption)}\" data-caption=\"{_e(target_caption)}\" loading=\"lazy\">"
            )
        else:
            parts.append("<div class=\"raw-thumb placeholder\">图片未内嵌</div>")
        parts.append("<div class=\"raw-image-info\"><div class=\"raw-file-line\">")
        if figure_no:
            goto_tab = target_tab_for(int(figure_no)) if target_tab_for else "minutes"
            parts.append(
                f"<a class=\"fig-ref\" href=\"#fig-{int(figure_no)}\" data-goto-tab=\"{_e(goto_tab)}\" data-target=\"fig-{int(figure_no)}\">见 图 {int(figure_no)}</a>"
            )
        parts.append(f"<span class=\"raw-filename\" title=\"{_e(filename)}\">{_e(filename)}</span>{_role_chip(role, True)}</div>")
        if caption:
            parts.append(f"<div class=\"raw-caption\">{_e(caption)}</div>")
        parts.append("</div></div>")
        return "".join(parts)

    size = _fmt_size(att.get("size"))
    text = str(att.get("text") or "").strip()
    chunks = [
        "<div class=\"raw-file\"><div class=\"raw-file-line\">",
        f"<span class=\"raw-file-badge\">FILE</span><span class=\"raw-filename\" title=\"{_e(filename)}\">{_e(filename)}</span><span class=\"raw-size\">{_e(size)}</span>{_role_chip('', False)}",
        "</div>",
    ]
    if text:
        chunks.append(
            f"<details class=\"raw-file-text\"><summary>查看文本内容（截取）</summary><pre>{_e(text)}</pre></details>"
        )
    chunks.append("</div>")
    return "".join(chunks)


def _render_raw_messages(raw_messages: list[dict[str, Any]], target_tab_for: Any = None) -> str:
    if not raw_messages:
        return "<p class=\"empty-note\">本场纪要还没有用户输入。</p>"
    items: list[str] = []
    for message in raw_messages:
        attachments = message.get("attachments") or []
        text = str(message.get("text") or "").strip()
        seq = message.get("seq")
        seq_label = f"#{seq}" if isinstance(seq, int) and seq > 0 else "随手"
        when = _fmt(message.get("created_at"))
        kind = str(message.get("kind") or "text")
        kind_label = {"text": "文字", "attachment": "附件", "mixed": "图文"}.get(kind, kind)
        att_html = "".join(_render_raw_attachment(att, target_tab_for) for att in attachments) if attachments else ""
        text_html = f"<div class=\"raw-text\">{_e(text)}</div>" if text else ""
        labels = [str(label) for label in (message.get("labels") or []) if str(label)]
        labels_attr = f' data-labels="{_e(",".join(labels))}"' if labels else ""
        seq_attr = f' data-seq="{int(seq)}"' if isinstance(seq, int) and seq > 0 else ""
        label_html = ""
        if labels:
            chips = "".join(
                f'<span class="raw-label-chip" data-label="{_e(label)}">{_e(LABEL_BY_VALUE.get(label, label))}</span>'
                for label in labels
            )
            label_html = f'<div class="raw-labels">{chips}</div>'
        source_url = str(message.get("source_url") or "").strip()
        source_title = str(message.get("source_title") or "").strip()
        source_html = ""
        if source_url:
            source_label = source_title or source_url
            source_html = (
                '<div class="raw-source"><span class="raw-source-badge">网页剪藏</span>'
                f'<a class="raw-source-link" href="{_e(source_url)}" target="_blank" rel="noopener noreferrer">{_e(source_label)}</a>'
                f'<span class="raw-source-url">{_e(source_url)}</span></div>'
            )
        att_block = f'<div class="raw-attachments">{att_html}</div>' if att_html else ""
        items.append(
            f"<article class=\"raw-item\"{seq_attr}{labels_attr}>"
            "<div class=\"raw-rail\"><span class=\"raw-dot\"></span></div>"
            f"<div class=\"raw-card\"><header class=\"raw-head\"><span class=\"raw-seq\">{_e(seq_label)}</span><time>{_e(when)}</time><span class=\"raw-kind\">{_e(kind_label)}</span></header>"
            f"{label_html}{source_html}{text_html}"
            f"{att_block}"
            "</div></article>"
        )
    return "<div class=\"raw-list\">" + "".join(items) + "</div>"


_AI_FIGURE_RE = re.compile(r'<figure data-fig="(\d+)"></figure>')


def _resolve_ai_tabs(
    ai_document: dict[str, Any],
    figure_by_no: dict[int, dict[str, Any]],
) -> tuple[list[dict[str, str]], dict[int, str]]:
    """把 AI 片段里的 <figure data-fig="N"> 占位替换为真实插图；重复引用变成图号跳转，缺失的图补在末尾。"""
    raw_tabs = ai_document.get("tabs") if isinstance(ai_document.get("tabs"), list) else []
    tabs: list[dict[str, str]] = []
    figure_tab_by_no: dict[int, str] = {}
    placed: set[int] = set()

    for index, raw_tab in enumerate(raw_tabs):
        if not isinstance(raw_tab, dict):
            continue
        key = f"ai-{len(tabs)}"
        label = str(raw_tab.get("label") or f"正文 {len(tabs) + 1}")
        fragment = str(raw_tab.get("html") or "")

        def replace(match: re.Match[str]) -> str:
            number = int(match.group(1))
            item = figure_by_no.get(number)
            if item is None:
                return ""
            if number not in placed:
                placed.add(number)
                figure_tab_by_no[number] = key
                return _render_figure(item)
            target = figure_tab_by_no.get(number) or (tabs[0]["key"] if tabs else key)
            return f'<a class="fig-ref" href="#fig-{number}" data-goto-tab="{_e(target)}" data-target="fig-{number}">见 图 {number}</a>'

        resolved = _AI_FIGURE_RE.sub(replace, fragment)
        tabs.append({"key": key, "label": label, "html": resolved})

    if not tabs:
        tabs.append({"key": "ai-0", "label": "正文", "html": ""})
    missing = [number for number in sorted(figure_by_no) if number not in placed]
    if missing:
        last = tabs[-1]
        extra = "".join(_render_figure(figure_by_no[number]) for number in missing)
        last["html"] += (
            f"<section class=\"section\"><h2>其他配图</h2><div class=\"figures\">{extra}</div></section>"
        )
        for number in missing:
            figure_tab_by_no[number] = last["key"]
    return tabs, figure_tab_by_no


_STYLE = """
:root{color-scheme:light;--ink:#24211c;--muted:#6f6a61;--faint:#9a9388;--line:#e8e3da;--paper:#fffdf9;--bg:#f2efe9;--accent:#2f6b57;--accent-deep:#1f4d3f;--accent-soft:#eaf2ee;--accent-border:#c8dfd2;--warm:#b9773d;--warm-soft:#fbf1e6;--radius:20px;}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:radial-gradient(circle at 12% 0%,#e7efe9 0,transparent 38%),radial-gradient(circle at 88% 8%,#f6ead9 0,transparent 34%),var(--bg);color:var(--ink);font-family:'Segoe UI','PingFang SC','Microsoft YaHei',system-ui,sans-serif;line-height:1.75;font-size:15px;-webkit-font-smoothing:antialiased;}
.shell{max-width:1040px;margin:0 auto;padding:28px 22px 48px;}
.hero{position:relative;overflow:hidden;border-radius:26px;padding:38px 42px 30px;color:#fff;background:linear-gradient(135deg,#173d32 0%,#245746 52%,#3d7a64 100%);box-shadow:0 24px 60px rgba(31,77,63,.26);}
.hero::before{content:'';position:absolute;right:-80px;top:-110px;width:340px;height:340px;border-radius:50%;background:radial-gradient(circle,rgba(255,255,255,.18),transparent 68%);pointer-events:none;}
.hero::after{content:'';position:absolute;left:-60px;bottom:-140px;width:300px;height:300px;border-radius:50%;background:radial-gradient(circle,rgba(232,196,142,.22),transparent 70%);pointer-events:none;}
.hero-inner{position:relative;z-index:1;}
.hero-top{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:14px;}
.kicker{font-size:11px;letter-spacing:.2em;font-weight:700;color:rgba(255,255,255,.78);text-transform:uppercase;}
.print-btn{appearance:none;border:1px solid rgba(255,255,255,.35);background:rgba(255,255,255,.12);color:#fff;border-radius:999px;padding:5px 13px;font-size:12px;cursor:pointer;font-family:inherit;backdrop-filter:blur(6px);}
.print-btn:hover{background:rgba(255,255,255,.22);}
.hero h1{font-size:34px;line-height:1.32;margin:0 0 14px;letter-spacing:-.02em;font-weight:730;color:#fff;}
.badge{display:inline-block;vertical-align:middle;margin-left:10px;padding:3px 11px;border-radius:999px;border:1px solid rgba(255,255,255,.35);background:rgba(255,255,255,.16);color:#fff;font-size:12px;font-weight:600;letter-spacing:0;}
.badge-ai{background:rgba(232,196,142,.22);border-color:rgba(232,196,142,.5);color:#f7dfbd;}
.hero-meta{display:flex;flex-wrap:wrap;gap:6px 18px;font-size:12.5px;color:rgba(255,255,255,.82);}
.hero-meta b{font-weight:600;color:#fff;}
.hero-context{margin-top:16px;padding:10px 14px;border-left:3px solid #e8c48e;border-radius:0 10px 10px 0;background:rgba(255,255,255,.10);font-size:13px;color:rgba(255,255,255,.9);}
.hero-context strong{color:#f7dfbd;font-weight:600;}
.stats{display:flex;flex-wrap:wrap;gap:10px;margin-top:20px;}
.stat{min-width:104px;padding:9px 14px;border-radius:13px;border:1px solid rgba(255,255,255,.16);background:rgba(255,255,255,.10);backdrop-filter:blur(4px);}
.stat strong{display:block;font-size:20px;line-height:1.2;color:#fff;font-weight:700;letter-spacing:-.01em;}
.stat span{font-size:11px;color:rgba(255,255,255,.72);letter-spacing:.04em;}
.tabbar{position:sticky;top:12px;z-index:30;margin:18px 0;padding:7px;border:1px solid var(--line);border-radius:18px;background:rgba(255,253,249,.88);backdrop-filter:blur(14px);box-shadow:0 10px 30px rgba(35,33,29,.08);display:flex;justify-content:center;}
.tabbar-inner{display:flex;flex-wrap:wrap;gap:5px;justify-content:center;}
.tab-btn{appearance:none;border:none;background:transparent;color:var(--muted);font-family:inherit;font-size:13.5px;font-weight:600;padding:8px 18px;border-radius:12px;cursor:pointer;display:inline-flex;align-items:center;gap:7px;transition:background .18s,color .18s,transform .18s;}
.tab-btn:hover{color:var(--accent-deep);background:#f1f5f2;}
.tab-btn.is-active{background:var(--accent);color:#fff;box-shadow:0 6px 16px rgba(47,107,87,.26);}
.tab-count{display:inline-grid;place-items:center;min-width:20px;height:20px;padding:0 6px;border-radius:999px;background:rgba(0,0,0,.07);font-size:11px;font-weight:700;}
.tab-btn.is-active .tab-count{background:rgba(255,255,255,.22);}
.content{background:var(--paper);border:1px solid var(--line);border-radius:24px;box-shadow:0 18px 50px rgba(35,33,29,.08);padding:34px 42px 36px;min-height:320px;}
.tab-panel{display:none;}
.tab-panel.is-active{display:block;animation:fadeUp .22s ease;}
@keyframes fadeUp{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
.section{margin-top:28px;}.section:first-child{margin-top:0;}
.section>h2{font-size:18px;margin:0 0 14px;padding-bottom:9px;border-bottom:1px solid var(--line);letter-spacing:-.01em;display:flex;align-items:center;gap:9px;}
.section>h2::before{content:'';width:4px;height:16px;border-radius:2px;background:var(--accent);display:inline-block;}
.lead{font-size:16px;line-height:1.9;color:#35312c;margin:0;padding:16px 18px;border-radius:14px;background:linear-gradient(180deg,#f8faf8,#f3f7f4);border:1px solid #e3ede7;}
.topics{display:flex;flex-direction:column;gap:16px;}
.topic-card{padding:18px 20px 16px;border:1px solid var(--line);border-radius:16px;background:#fffefb;box-shadow:0 2px 0 rgba(35,33,29,.02);}
.topic-head{display:flex;align-items:center;gap:10px;margin-bottom:8px;}
.topic-no{display:inline-grid;place-items:center;flex:none;width:29px;height:29px;border-radius:9px;background:var(--accent-soft);color:var(--accent);font-size:12px;font-weight:700;letter-spacing:.02em;}
.topic-head h3{font-size:16px;margin:0;font-weight:660;line-height:1.45;}
.points{display:flex;flex-direction:column;}
.point-row{display:flex;align-items:flex-start;gap:10px;margin:5px 0;color:#38342e;font-size:14.5px;line-height:1.75;}
.point-dot{flex:none;width:5px;height:5px;border-radius:50%;background:var(--accent);margin-top:10px;}
.point-text{min-width:0;}
.topic-card .figures{margin:8px 0 12px 15px;}
.figures{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:16px;}
.figure{margin:0;border:1px solid var(--line);border-radius:16px;overflow:hidden;background:#fff;break-inside:avoid;page-break-inside:avoid;transition:box-shadow .2s,transform .2s;}
.figure:hover{box-shadow:0 12px 30px rgba(35,33,29,.10);}
.figure-media{display:grid;place-items:center;background:#f6f4ef;}
.figure-media img{display:block;width:100%;max-height:560px;object-fit:contain;cursor:zoom-in;}
.figure figcaption,.gallery-card figcaption{padding:10px 13px 12px;border-top:1px solid var(--line);background:#fffdf9;}
.fig-title{display:flex;align-items:flex-start;gap:8px;font-size:13px;line-height:1.6;}
.fig-no{flex:none;display:inline-block;font-size:11px;font-weight:700;color:var(--accent);background:var(--accent-soft);border-radius:6px;padding:1px 7px;margin-top:1px;letter-spacing:.02em;}
.fig-caption{color:#35312c;font-weight:550;}
.fig-meta{display:flex;flex-wrap:wrap;gap:4px 12px;margin-top:5px;color:var(--faint);font-size:11.5px;line-height:1.55;}
.fig-context{color:var(--muted);}
.action-list{margin:0;padding:0;list-style:none;}
.action-list li{position:relative;padding:9px 0 9px 25px;border-bottom:1px dashed var(--line);}
.action-list li::before{content:'';position:absolute;left:2px;top:15px;width:10px;height:10px;border:1.5px solid var(--accent);border-radius:3px;background:#fff;}
.action-list li:last-child{border-bottom:none;}
.action-extra{color:var(--muted);font-size:12px;}
.decision-list,.question-list{margin:0;padding:0;list-style:none;}
.decision-list li,.question-list li{position:relative;padding:6px 0 6px 18px;color:#38342e;}
.decision-list li::before{content:'';position:absolute;left:2px;top:14px;width:6px;height:6px;border-radius:50%;background:var(--accent);}
.question-list li::before{content:'?';position:absolute;left:0;top:6px;color:var(--warm);font-weight:700;font-size:12px;}
.sources{display:flex;flex-wrap:wrap;align-items:center;gap:6px;color:var(--muted);font-size:12px;}
.source-chip{display:inline-block;padding:1px 9px;border:1px solid var(--line);border-radius:999px;background:#faf8f4;color:var(--muted);font-size:11.5px;}
.other-note,.empty-note{color:var(--muted);font-size:12.5px;margin:0 0 12px;}
.gallery-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:18px;}
.gallery-card{margin:0;border:1px solid var(--line);border-radius:16px;overflow:hidden;background:#fff;break-inside:avoid;display:flex;flex-direction:column;transition:box-shadow .2s,transform .2s;}
.gallery-card:hover{box-shadow:0 14px 34px rgba(35,33,29,.12);transform:translateY(-2px);}
.gallery-media{display:grid;place-items:center;background:#f6f4ef;min-height:160px;}
.gallery-media img{display:block;width:100%;max-height:420px;object-fit:contain;cursor:zoom-in;}
.gallery-actions{margin-top:7px;}
.fig-link{font-size:11.5px;color:var(--accent);text-decoration:none;font-weight:600;}
.fig-link:hover{text-decoration:underline;}
.raw-list{position:relative;display:flex;flex-direction:column;gap:14px;}
.raw-item{display:flex;gap:12px;}
.raw-rail{position:relative;flex:none;width:14px;display:flex;justify-content:center;}
.raw-rail::before{content:'';position:absolute;top:16px;bottom:-16px;width:2px;background:linear-gradient(180deg,var(--accent-border),#f1ede6);}
.raw-item:last-child .raw-rail::before{display:none;}
.raw-dot{width:9px;height:9px;border-radius:50%;background:var(--accent);border:2px solid var(--paper);box-shadow:0 0 0 2px var(--accent-border);margin-top:8px;position:relative;z-index:1;}
.raw-card{flex:1 1 auto;min-width:0;padding:11px 14px 12px;border:1px solid var(--line);border-radius:14px;background:#fffefb;}
.raw-head{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:5px;font-size:11.5px;color:var(--faint);}
.raw-seq{font-weight:700;color:var(--accent);background:var(--accent-soft);border-radius:6px;padding:1px 7px;font-size:11px;}
.raw-kind{margin-left:auto;border:1px solid var(--line);border-radius:999px;padding:0 8px;background:#faf8f4;}
.raw-text{white-space:pre-wrap;word-break:break-word;color:#33302b;font-size:14px;line-height:1.75;}
.raw-labels{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 7px;}
.raw-label-chip{display:inline-flex;align-items:center;border-radius:999px;padding:1px 9px;font-size:11px;font-weight:600;color:#5b4a2f;background:#f6f0e4;border:1px solid #eadfc9;}
.raw-label-chip[data-label="decision"]{color:#1f5c3a;background:#eaf5ee;border-color:#cfe8d8;}
.raw-label-chip[data-label="action"]{color:#7a4a10;background:#fdf3e4;border-color:#f3dfc0;}
.raw-label-chip[data-label="question"]{color:#8a3a2f;background:#fbeeea;border-color:#f2d2cc;}
.raw-source{display:flex;flex-wrap:wrap;align-items:baseline;gap:6px;margin:0 0 7px;font-size:12px;line-height:1.6;}
.raw-source-badge{flex:none;border-radius:6px;padding:1px 6px;background:#eef3f8;color:#2f5d86;font-size:10.5px;font-weight:700;}
.raw-source-link{color:#2f5d86;text-decoration:underline;font-weight:600;word-break:break-all;}
.raw-source-url{color:var(--faint);word-break:break-all;font-size:11px;}
@media print{.raw-source-link{color:#33302b;text-decoration:none;}.raw-label-chip{border-color:#ddd;}}
.raw-attachments{display:flex;flex-direction:column;gap:9px;margin-top:8px;}
.raw-image{display:flex;gap:10px;align-items:flex-start;padding:7px;border:1px solid var(--line);border-radius:12px;background:#fbfaf7;}
.raw-thumb{flex:none;width:92px;height:72px;object-fit:cover;border-radius:8px;border:1px solid var(--line);background:#f1eee8;cursor:zoom-in;}
.raw-thumb.placeholder{display:grid;place-items:center;font-size:10px;color:var(--faint);}
.raw-image-info{flex:1 1 auto;min-width:0;}
.raw-file-line{display:flex;flex-wrap:wrap;align-items:center;gap:6px;font-size:11.5px;color:var(--muted);}
.raw-filename{max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#4c463e;}
.raw-caption{font-size:11.5px;color:var(--muted);line-height:1.55;margin-top:3px;}
.raw-size{color:var(--faint);font-size:11px;}
.raw-file{padding:8px 10px;border:1px dashed var(--line);border-radius:10px;background:#fbfaf7;}
.raw-file-badge{font-size:9px;font-weight:700;letter-spacing:.06em;color:var(--accent);background:var(--accent-soft);border-radius:4px;padding:2px 5px;}
.raw-file-text{margin-top:6px;font-size:12px;color:var(--muted);}
.raw-file-text summary{cursor:pointer;color:var(--accent);font-weight:600;font-size:11.5px;}
.raw-file-text pre{margin:6px 0 0;padding:8px 10px;border-radius:8px;background:#f6f4ef;color:#4c463e;white-space:pre-wrap;word-break:break-word;font-family:var(--mono,ui-monospace,Consolas,monospace);font-size:11.5px;line-height:1.6;max-height:260px;overflow:auto;}
.fig-ref{display:inline-flex;align-items:center;gap:3px;padding:1px 7px;border-radius:999px;background:var(--accent);color:#fff;text-decoration:none;font-size:10.5px;font-weight:600;cursor:pointer;}
.fig-ref:hover{background:var(--accent-deep);}
.role-chip{display:inline-block;padding:0 7px;border-radius:999px;font-size:10.5px;border:1px solid var(--line);background:#faf8f4;color:var(--muted);}
.role-chip.is-source{color:var(--accent);border-color:var(--accent-border);background:var(--accent-soft);}
.role-chip.is-illustration{color:var(--warm);border-color:#eed7bf;background:var(--warm-soft);}
.foot{margin-top:22px;padding:16px 6px 0;border-top:1px solid var(--line);color:var(--faint);font-size:11.5px;display:flex;flex-wrap:wrap;justify-content:space-between;gap:6px 16px;}
.flash{animation:flash 1.5s ease;}
@keyframes flash{0%,100%{box-shadow:none}25%{box-shadow:0 0 0 4px rgba(47,107,87,.22)}}
.lightbox{position:fixed;inset:0;z-index:100;display:none;place-items:center;padding:28px;background:rgba(20,18,15,.82);backdrop-filter:blur(4px);}
.lightbox.is-open{display:grid;}
.lightbox-inner{position:relative;display:flex;flex-direction:column;align-items:center;gap:10px;max-width:min(92vw,1200px);max-height:92vh;}
.lightbox-inner img{display:block;max-width:100%;max-height:calc(92vh - 64px);object-fit:contain;border-radius:12px;background:#fff;box-shadow:0 24px 70px rgba(0,0,0,.4);}
.lightbox-close{position:absolute;top:-14px;right:-14px;width:36px;height:36px;border-radius:999px;border:1px solid rgba(255,255,255,.35);background:rgba(25,23,20,.88);color:#fff;font-size:18px;line-height:1;cursor:pointer;}
.lightbox-caption{color:rgba(255,255,255,.86);font-size:12px;max-width:100%;text-align:center;}
noscript{display:block;margin:12px 0;padding:10px 14px;border-radius:10px;background:var(--warm-soft);color:var(--warm);font-size:12px;}
.ai-kicker{font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:var(--accent);font-weight:700;margin-bottom:5px;}
.ai-lead{font-size:15.5px;line-height:1.9;color:#35312c;margin:0 0 14px;padding:15px 18px;border-radius:14px;background:linear-gradient(180deg,#f8faf8,#f3f7f4);border:1px solid #e3ede7;}
.ai-muted{color:var(--faint);font-size:12px;line-height:1.65;}
.ai-stack{display:flex;flex-direction:column;gap:14px;}
.ai-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px;margin:12px 0;}
.ai-card{padding:15px 17px;border:1px solid var(--line);border-radius:16px;background:#fffefb;break-inside:avoid;page-break-inside:avoid;}
.ai-card h3{font-size:15.5px;margin:0 0 6px;line-height:1.5;}
.ai-card h4{font-size:14px;margin:0 0 5px;}
.ai-card p{margin:5px 0;color:#38342e;font-size:14px;line-height:1.75;}
.ai-card ul,.ai-card ol{margin:5px 0 0;padding-left:18px;font-size:13.5px;line-height:1.75;}
.ai-card.is-accent{background:linear-gradient(180deg,#f2f8f4,#eaf3ee);border-color:var(--accent-border);}
.ai-card.is-warm{background:linear-gradient(180deg,#fdf7ef,#fbf1e6);border-color:#eed7bf;}
.ai-card.is-muted{background:#faf8f4;}
.ai-callout{display:flex;flex-direction:column;gap:4px;padding:12px 16px;border:1px solid var(--accent-border);border-radius:14px;background:var(--accent-soft);margin:12px 0;break-inside:avoid;page-break-inside:avoid;}
.ai-callout.is-info{background:linear-gradient(180deg,#f4f9f6,#eef6f1);border-color:var(--accent-border);}
.ai-callout.is-warn{background:linear-gradient(180deg,#fdf8f1,#fbf1e6);border-color:#eed7bf;}
.ai-callout.is-ok{background:linear-gradient(180deg,#f3faf5,#eaf5ee);border-color:#bfdccb;}
.ai-callout-title{font-size:13.5px;font-weight:700;color:var(--accent-deep);}
.ai-callout.is-warn .ai-callout-title{color:var(--warm);}
.ai-callout-body{font-size:13.5px;color:#3f3a33;line-height:1.75;}
.ai-callout-body ul,.ai-callout-body ol{margin:4px 0 0;padding-left:18px;}
.ai-steps{display:flex;flex-direction:column;gap:10px;margin:8px 0 4px;}
.ai-step{display:flex;gap:12px;padding:12px 14px;border:1px solid var(--line);border-radius:14px;background:#fffefb;break-inside:avoid;page-break-inside:avoid;}
.ai-step-no{flex:none;display:inline-grid;place-items:center;width:32px;height:32px;border-radius:10px;background:var(--accent-soft);color:var(--accent);font-size:12px;font-weight:700;letter-spacing:.02em;}
.ai-step-body{flex:1 1 auto;min-width:0;}
.ai-step-title{font-size:14.5px;font-weight:600;color:#2f2b26;line-height:1.65;}
.ai-step-text{font-size:13.5px;color:#4c463e;line-height:1.75;margin-top:3px;}
.ai-step .figures{margin:8px 0 2px;}
.ai-step .figures .figure-media img{max-height:420px;}
.ai-checklist{list-style:none;padding:0;margin:8px 0;display:flex;flex-direction:column;gap:7px;}
.ai-checklist li{position:relative;padding:8px 12px 8px 34px;border:1px solid var(--line);border-radius:11px;background:#fffefb;font-size:13.5px;line-height:1.7;break-inside:avoid;page-break-inside:avoid;}
.ai-checklist li::before{content:'✓';position:absolute;left:10px;top:9px;width:16px;height:16px;display:grid;place-items:center;border-radius:5px;background:var(--accent-soft);color:var(--accent);font-size:11px;font-weight:700;}
.ai-table-wrap{overflow-x:auto;margin:10px 0;border:1px solid var(--line);border-radius:14px;background:#fffefb;}
.ai-table{width:100%;border-collapse:collapse;font-size:13px;line-height:1.65;}
.ai-table th{background:#f4f8f5;color:#3f4f47;font-weight:600;text-align:left;padding:9px 12px;border-bottom:1px solid var(--line);white-space:nowrap;}
.ai-table td{padding:9px 12px;border-bottom:1px solid #f1ede6;vertical-align:top;color:#3f3a33;}
.ai-table tr:last-child td{border-bottom:none;}
.ai-table tbody tr:nth-child(even) td{background:#fcfbf8;}
.ai-tags{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0;}
.ai-tag{display:inline-block;padding:2px 9px;border-radius:999px;border:1px solid var(--line);background:#faf8f4;color:var(--muted);font-size:11.5px;}
.ai-badge{display:inline-block;padding:2px 8px;border-radius:6px;background:var(--accent-soft);color:var(--accent);font-size:11px;font-weight:700;}
.ai-quote{margin:12px 0;padding:12px 16px;border-left:3px solid var(--accent);border-radius:0 12px 12px 0;background:#f7faf8;color:#3f3a33;font-size:13.5px;line-height:1.8;}
.ai-divider{border:none;border-top:1px dashed var(--line);margin:20px 0;}
.ai-metrics{display:flex;flex-wrap:wrap;gap:10px;margin:12px 0;}
.ai-metric{min-width:110px;padding:9px 14px;border:1px solid var(--line);border-radius:13px;background:#fffefb;}
.ai-metric-value{font-size:20px;font-weight:700;color:var(--accent-deep);line-height:1.2;}
.ai-metric-label{font-size:11px;color:var(--faint);margin-top:2px;}
.ai-timeline{display:flex;flex-direction:column;gap:0;margin:10px 0;}
.ai-timeline-item{display:flex;gap:12px;padding:8px 0;border-bottom:1px dashed var(--line);break-inside:avoid;}
.ai-timeline-item:last-child{border-bottom:none;}
.ai-timeline-time{flex:none;width:92px;color:var(--faint);font-size:11.5px;padding-top:2px;}
.ai-timeline-body{flex:1 1 auto;min-width:0;font-size:13.5px;color:#3f3a33;}
.ai-kv{display:flex;flex-direction:column;gap:0;margin:10px 0;border:1px solid var(--line);border-radius:14px;overflow:hidden;}
.ai-kv-row{display:flex;gap:12px;padding:9px 14px;border-bottom:1px solid #f1ede6;}
.ai-kv-row:last-child{border-bottom:none;}
.ai-kv-key{flex:none;width:104px;color:var(--muted);font-size:12px;}
.ai-kv-val{flex:1 1 auto;min-width:0;font-size:13px;color:#3f3a33;}
@media (max-width:760px){.shell{padding:14px 10px 30px;}.hero{padding:26px 20px 22px;border-radius:20px;}.hero h1{font-size:26px;}.content{padding:22px 16px 24px;border-radius:18px;}.tabbar{top:6px;border-radius:14px;}.tab-btn{padding:7px 12px;font-size:12.5px;}.topic-card{padding:14px 13px 12px;}.topic-card .figures{margin-left:0;}.raw-thumb{width:72px;height:58px;}.stats{gap:7px;}.stat{min-width:84px;padding:7px 10px;}.stat strong{font-size:17px;}.ai-grid{grid-template-columns:1fr;}.ai-step{padding:10px 11px;gap:9px;}.ai-step-no{width:28px;height:28px;}.ai-timeline-time{width:72px;}.ai-kv-key{width:84px;}.ai-table-wrap{margin-left:-2px;margin-right:-2px;}}
@media print{
  @page{margin:14mm;}
  body{background:#fff;}
  .shell{max-width:none;padding:0;}
  .hero{background:#fff!important;color:var(--ink)!important;border:1px solid var(--line);box-shadow:none;padding:0 0 16px;border-radius:0;border-width:0 0 2px;overflow:visible;}
  .hero::before,.hero::after{display:none;}.kicker{color:var(--accent)!important;}.hero h1{color:var(--ink)!important;font-size:28px;}.badge{color:var(--accent)!important;border-color:var(--accent-border)!important;background:var(--accent-soft)!important;}.hero-meta{color:var(--muted)!important;}.hero-meta b{color:var(--ink)!important;}.hero-context{background:#f7f9f8!important;color:#3d4f48!important;}.hero-context strong{color:var(--accent)!important;}.stats{display:none;}.print-btn,.tabbar,.lightbox,.gallery-actions{display:none!important;}
  .content{border:none;box-shadow:none;border-radius:0;padding:0;min-height:0;}
  .tab-panel{display:block!important;animation:none!important;}
  [data-panel="gallery"]{display:none!important;}
  #panel-raw{break-before:page;page-break-before:always;}
  #panel-raw .raw-rail::before{background:#e6e1d8;}
  .figure,.topic-card,.raw-card,.raw-image,.gallery-card,.ai-step,.ai-card,.ai-callout,.ai-checklist li,.ai-metric,.ai-timeline-item,.ai-table tr{break-inside:avoid;page-break-inside:avoid;}
  .ai-grid{grid-template-columns:repeat(2,minmax(0,1fr));}
  .ai-table-wrap{overflow:visible;}
  .ai-callout,.ai-card,.ai-step{box-shadow:none;}
  .figure-media img,.gallery-media img{max-height:420px;}
  .raw-thumb{width:84px;height:64px;}
  .section>h2,h3{break-after:avoid;page-break-after:avoid;}
  .foot{border-top-color:#ddd;margin-top:18px;}
}
"""

_SCRIPT = """
(function(){
  var tabButtons = Array.prototype.slice.call(document.querySelectorAll('.tab-btn[data-tab]'));
  var panels = Array.prototype.slice.call(document.querySelectorAll('.tab-panel[data-panel]'));
  var validTabs = tabButtons.map(function(b){ return b.getAttribute('data-tab'); });
  function activateTab(name, updateHash){
    if (validTabs.indexOf(name) === -1) name = 'minutes';
    tabButtons.forEach(function(btn){
      var active = btn.getAttribute('data-tab') === name;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-selected', active ? 'true' : 'false');
      btn.tabIndex = active ? 0 : -1;
    });
    panels.forEach(function(panel){
      var active = panel.getAttribute('data-panel') === name;
      panel.classList.toggle('is-active', active);
    });
    if (updateHash !== false) {
      try { window.history.replaceState(null, '', '#' + name); } catch (err) {}
    }
  }
  tabButtons.forEach(function(btn, idx){
    btn.addEventListener('click', function(){ activateTab(btn.getAttribute('data-tab')); });
    btn.addEventListener('keydown', function(event){
      var next = null;
      if (event.key === 'ArrowRight') next = (idx + 1) % tabButtons.length;
      else if (event.key === 'ArrowLeft') next = (idx - 1 + tabButtons.length) % tabButtons.length;
      else if (event.key === 'Home') next = 0;
      else if (event.key === 'End') next = tabButtons.length - 1;
      if (next !== null) { event.preventDefault(); tabButtons[next].focus(); activateTab(tabButtons[next].getAttribute('data-tab')); }
    });
  });
  var initial = (window.location.hash || '').replace('#', '');
  if (validTabs.indexOf(initial) !== -1) activateTab(initial, false);

  // 配图/原始记录里的缩略图复用正文中已内嵌的图片，避免重复体积。
  document.querySelectorAll('img[data-clone]').forEach(function(img){
    var source = document.getElementById(img.getAttribute('data-clone'));
    if (source) { var src = source.getAttribute('src'); if (src) img.setAttribute('src', src); }
  });

  // 原始记录里的“见图 N”跳回纪要对应位置。
  document.querySelectorAll('[data-goto-tab]').forEach(function(link){
    link.addEventListener('click', function(event){
      event.preventDefault();
      activateTab(link.getAttribute('data-goto-tab'));
      var target = document.getElementById(link.getAttribute('data-target'));
      if (target) {
        window.setTimeout(function(){
          target.scrollIntoView({ behavior: 'smooth', block: 'center' });
          target.classList.add('flash');
          window.setTimeout(function(){ target.classList.remove('flash'); }, 1600);
        }, 30);
      }
    });
  });

  // 图片点击放大。
  var lightbox = document.getElementById('lightbox');
  var lightboxImg = document.getElementById('lightbox-img');
  var lightboxCaption = document.getElementById('lightbox-caption');
  function openLightbox(src, caption){
    if (!lightbox || !lightboxImg) return;
    lightboxImg.src = src; lightboxImg.alt = caption || '';
    if (lightboxCaption) lightboxCaption.textContent = caption || '';
    lightbox.classList.add('is-open');
    document.body.style.overflow = 'hidden';
  }
  function closeLightbox(){
    if (!lightbox) return;
    lightbox.classList.remove('is-open');
    if (lightboxImg) lightboxImg.src = '';
    document.body.style.overflow = '';
  }
  document.addEventListener('click', function(event){
    var target = event.target;
    if (target && target.classList && target.classList.contains('zoomable')) {
      var src = target.currentSrc || target.getAttribute('src') || '';
      if (src) openLightbox(src, target.getAttribute('data-caption') || target.getAttribute('alt') || '');
      event.preventDefault();
    }
  });
  if (lightbox) {
    lightbox.addEventListener('click', function(event){ if (event.target === lightbox) closeLightbox(); });
    var closeBtn = lightbox.querySelector('.lightbox-close');
    if (closeBtn) closeBtn.addEventListener('click', closeLightbox);
  }
  document.addEventListener('keydown', function(event){ if (event.key === 'Escape') closeLightbox(); });
})();
"""


def render_html_minutes(
    title: str,
    content: dict[str, Any],
    session: dict[str, Any],
    version: int,
    illustrations: list[dict[str, Any]],
    raw_messages: list[dict[str, Any]] | None = None,
) -> str:
    started = _fmt(session.get("started_at"))
    archived_at = _fmt(session.get("archived_at"))
    status = "已归档" if session.get("status") == "archived" else "记录中"
    time_range = f"{started} - {archived_at}" if archived_at else f"{started} - 记录中"
    context = (session.get("context_text") or "").strip()
    overview = content.get("overview") or ""
    raw_topics = content.get("topics")
    topics = [topic for topic in raw_topics if isinstance(topic, dict)] if isinstance(raw_topics, list) else []
    figure_items = [dict(item) for item in illustrations if isinstance(item, dict) and item.get("data_url")]
    figures_by_topic, unmatched = plan_illustrations(topics, figure_items)
    all_figures = ordered_figures(topics, figures_by_topic, unmatched)
    total_figures = len(all_figures)
    raw_messages = raw_messages or []

    decisions = _list_items(content.get("decisions"))
    questions = _list_items(content.get("open_questions"))
    actions = content.get("action_items") or []
    action_count = 0
    action_html: list[str] = []
    if isinstance(actions, list):
        for item in actions:
            if isinstance(item, dict):
                task = item.get("task") or item.get("text") or ""
                owner = item.get("owner") or ""
                due = item.get("due") or ""
            else:
                task, owner, due = str(item), "", ""
            if not task:
                continue
            extra = "".join(
                f" <span class=\"action-extra\">（{_e(label)}：{_e(value)}）</span>"
                for label, value in (("负责人", owner), ("截止", due)) if value
            )
            action_html.append(f"<li>{_e(task)}{extra}</li>")
            action_count += 1
    sources = content.get("sources") or []
    raw_count = len(raw_messages)
    kicker = "WHIMNOTE · 互动图文纪要" if total_figures else "WHIMNOTE · 智能纪要"

    parts: list[str] = [
        "<!doctype html>",
        "<html lang=\"zh-CN\">",
        "<head>",
        "<meta charset=\"utf-8\">",
        f"<title>{_e(title)} · 纪要</title>",
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">",
        f"<style>{_STYLE}</style>",
        "</head>",
        "<body>",
        "<div class=\"shell\">",
        "<header class=\"hero\">",
        "<div class=\"hero-inner\">",
        "<div class=\"hero-top\">",
        f"<div class=\"kicker\">{kicker}</div>",
        "<button type=\"button\" class=\"print-btn\" onclick=\"window.print()\">打印 / 导出 PDF</button>",
        "</div>",
        f"<h1>{_e(title)}<span class=\"badge\">{_e(status)}</span></h1>",
        "<div class=\"hero-meta\">",
        f"<span><b>时间</b> {_e(time_range)}</span>",
        f"<span><b>总结</b> 第 {int(version)} 版 · 共 {int(session.get('head_seq') or 0)} 条记录 · {total_figures} 张配图</span>",
        "</div>",
    ]
    if context:
        parts.append(f"<div class=\"hero-context\"><strong>背景 / 主题：</strong>{_e(context)}</div>")
    parts.extend([
        "<div class=\"stats\">",
        f"<div class=\"stat\"><strong>{int(session.get('head_seq') or 0)}</strong><span>条原始记录</span></div>",
        f"<div class=\"stat\"><strong>{total_figures}</strong><span>张配图</span></div>",
        f"<div class=\"stat\"><strong>{len(decisions)}</strong><span>项决议</span></div>",
        f"<div class=\"stat\"><strong>{action_count}</strong><span>项待办</span></div>",
        "</div>",
        "</div></header>",
        "<nav class=\"tabbar\" role=\"tablist\" aria-label=\"文档视图\"><div class=\"tabbar-inner\">",
        "<button type=\"button\" class=\"tab-btn is-active\" role=\"tab\" id=\"tab-minutes\" aria-selected=\"true\" aria-controls=\"panel-minutes\" data-tab=\"minutes\">纪要</button>",
    ])
    if total_figures:
        parts.append(
            f"<button type=\"button\" class=\"tab-btn\" role=\"tab\" id=\"tab-gallery\" aria-selected=\"false\" aria-controls=\"panel-gallery\" data-tab=\"gallery\">配图 <span class=\"tab-count\">{total_figures}</span></button>"
        )
    parts.extend([
        f"<button type=\"button\" class=\"tab-btn\" role=\"tab\" id=\"tab-raw\" aria-selected=\"false\" aria-controls=\"panel-raw\" data-tab=\"raw\">原始记录 <span class=\"tab-count\">{raw_count}</span></button>",
        "</div></nav>",
        "<main class=\"content\">",
        "<section class=\"tab-panel is-active\" id=\"panel-minutes\" role=\"tabpanel\" aria-labelledby=\"tab-minutes\" data-panel=\"minutes\">",
    ])
    if overview:
        parts.append(f"<section class=\"section\"><h2>概述</h2><p class=\"lead\">{_e(overview)}</p></section>")
    parts.append(_render_topics(topics, figures_by_topic))
    if decisions:
        parts.append("<section class=\"section\"><h2>决议</h2><ul class=\"decision-list\">" + "".join(f"<li>{_e(item)}</li>" for item in decisions) + "</ul></section>")
    if action_html:
        parts.append("<section class=\"section\"><h2>待办</h2><ul class=\"action-list\">" + "".join(action_html) + "</ul></section>")
    if questions:
        parts.append("<section class=\"section\"><h2>待确认</h2><ul class=\"question-list\">" + "".join(f"<li>{_e(item)}</li>" for item in questions) + "</ul></section>")
    if sources:
        chips = "".join(f"<span class=\"source-chip\">消息 #{_e(seq)}</span>" for seq in sources)
        parts.append(f"<div class=\"sources\"><span>来源</span>{chips}</div>")
    if unmatched:
        heading = "其他配图" if topics else "配图"
        note = "以下配图未能按文字匹配到具体议题，按记录顺序附在这里。" if topics else "本场纪要暂无分议题结构，配图按记录顺序展示。"
        parts.append(f"<section class=\"section\"><h2>{heading}</h2><p class=\"other-note\">{note}</p>{_render_figures(unmatched)}</section>")
    parts.append("</section>")
    if total_figures:
        parts.append("<section class=\"tab-panel\" id=\"panel-gallery\" role=\"tabpanel\" aria-labelledby=\"tab-gallery\" data-panel=\"gallery\">")
        parts.append("<section class=\"section\"><h2>配图</h2><p class=\"other-note\">共 " + str(total_figures) + " 张配图，按文档出现顺序编号；点击可放大，点击「在纪要中查看」可跳到对应位置。</p>")
        parts.append(_render_gallery(all_figures))
        parts.append("</section></section>")
    parts.append("<section class=\"tab-panel\" id=\"panel-raw\" role=\"tabpanel\" aria-labelledby=\"tab-raw\" data-panel=\"raw\">")
    parts.append("<section class=\"section\"><h2>原始记录</h2><p class=\"other-note\">以下按时间顺序保留本场纪要的全部用户输入，未做改写；插图缩略图与正文共用同一份内嵌图片。</p>")
    parts.append(_render_raw_messages(raw_messages))
    parts.append("</section></section>")
    parts.extend([
        "</main>",
        "<footer class=\"foot\"><span>由 WhimNote 导出 · 共 " + str(int(session.get('head_seq') or 0)) + " 条记录 · " + str(total_figures) + " 张配图 · 原始记录见最后</span><span>本文件已内嵌图片，可离线分享或打印。</span></footer>",
        "</div>",
        "<div class=\"lightbox\" id=\"lightbox\" role=\"dialog\" aria-modal=\"true\" aria-label=\"图片预览\">",
        "<div class=\"lightbox-inner\"><button type=\"button\" class=\"lightbox-close\" aria-label=\"关闭预览\">×</button><img id=\"lightbox-img\" alt=\"\"><div class=\"lightbox-caption\" id=\"lightbox-caption\"></div></div>",
        "</div>",
        "<noscript><style>.tab-panel{display:block!important}.tabbar{display:none!important}img[data-clone]{display:none!important}</style><div class=\"shell\"><div class=\"content\">此文档的标签页与图片放大需要 JavaScript；已为你展开全部文字内容。</div></div></noscript>",
        f"<script>{_SCRIPT}</script>",
        "</body>",
        "</html>",
    ])
    return "\n".join(parts)




def render_ai_html_minutes(
    title: str,
    content: dict[str, Any],
    session: dict[str, Any],
    version: int,
    illustrations: list[dict[str, Any]],
    raw_messages: list[dict[str, Any]] | None,
    ai_document: dict[str, Any],
) -> str:
    """AI 编排版导出：大模型生成内容标签页，WhimNote 负责外壳、图片、配图、原始记录、交互与打印。"""
    started = _fmt(session.get("started_at"))
    archived_at = _fmt(session.get("archived_at"))
    status = "已归档" if session.get("status") == "archived" else "记录中"
    time_range = f"{started} - {archived_at}" if archived_at else f"{started} - 记录中"
    context = (session.get("context_text") or "").strip()
    raw_topics = content.get("topics")
    topics = [topic for topic in raw_topics if isinstance(topic, dict)] if isinstance(raw_topics, list) else []
    figure_items = [dict(item) for item in illustrations if isinstance(item, dict) and item.get("data_url")]
    figures_by_topic, unmatched = plan_illustrations(topics, figure_items)
    all_figures = ordered_figures(topics, figures_by_topic, unmatched)
    figure_by_no: dict[int, dict[str, Any]] = {}
    for bucket in list(figures_by_topic.values()) + [unmatched]:
        for item in bucket:
            number = int(item.get("figure_no") or 0)
            if number > 0:
                figure_by_no[number] = item
    ai_tabs, figure_tab_by_no = _resolve_ai_tabs(ai_document, figure_by_no)
    first_tab_key = ai_tabs[0]["key"] if ai_tabs else "ai-0"

    def target_tab_for(number: Any) -> str:
        try:
            return figure_tab_by_no.get(int(number), first_tab_key)
        except (TypeError, ValueError):
            return first_tab_key

    total_figures = len(all_figures)
    raw_messages = raw_messages or []
    raw_count = len(raw_messages)
    decisions = _list_items(content.get("decisions"))
    actions = content.get("action_items") or []
    action_count = sum(1 for item in actions if isinstance(item, dict) and (item.get("task") or item.get("text"))) if isinstance(actions, list) else 0
    kicker = str(ai_document.get("kicker") or "WHIMNOTE · AI 排版")
    layout_label = str(ai_document.get("layout_label") or "自定义")
    head_seq = int(session.get("head_seq") or 0)

    parts: list[str] = [
        "<!doctype html>",
        "<html lang=\"zh-CN\">",
        "<head>",
        "<meta charset=\"utf-8\">",
        f"<title>{_e(title)} · AI 排版纪要</title>",
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">",
        f"<style>{_STYLE}</style>",
        "</head>",
        "<body>",
        "<div class=\"shell\">",
        "<header class=\"hero\">",
        "<div class=\"hero-inner\">",
        "<div class=\"hero-top\">",
        f"<div class=\"kicker\">{_e(kicker)}</div>",
        "<button type=\"button\" class=\"print-btn\" onclick=\"window.print()\">打印 / 导出 PDF</button>",
        "</div>",
        f"<h1>{_e(title)}<span class=\"badge\">{_e(status)}</span><span class=\"badge badge-ai\">AI 编排</span></h1>",
        "<div class=\"hero-meta\">",
        f"<span><b>时间</b> {_e(time_range)}</span>",
        f"<span><b>总结</b> 第 {int(version)} 版 · 共 {head_seq} 条记录 · {total_figures} 张配图</span>",
        f"<span><b>排版</b> AI 编排 · {_e(layout_label)}</span>",
        "</div>",
    ]
    if context:
        parts.append(f"<div class=\"hero-context\"><strong>背景 / 主题：</strong>{_e(context)}</div>")
    parts.extend([
        "<div class=\"stats\">",
        f"<div class=\"stat\"><strong>{head_seq}</strong><span>条原始记录</span></div>",
        f"<div class=\"stat\"><strong>{total_figures}</strong><span>张配图</span></div>",
        f"<div class=\"stat\"><strong>{len(decisions)}</strong><span>项决议</span></div>",
        f"<div class=\"stat\"><strong>{action_count}</strong><span>项待办</span></div>",
        "</div>",
        "</div></header>",
        "<nav class=\"tabbar\" role=\"tablist\" aria-label=\"文档视图\"><div class=\"tabbar-inner\">",
    ])
    for index, tab in enumerate(ai_tabs):
        active = index == 0
        parts.append(
            f"<button type=\"button\" class=\"tab-btn{' is-active' if active else ''}\" role=\"tab\" id=\"tab-{tab['key']}\" aria-selected=\"{'true' if active else 'false'}\" aria-controls=\"panel-{tab['key']}\" data-tab=\"{tab['key']}\">{_e(tab['label'])}</button>"
        )
    if total_figures:
        parts.append(
            f"<button type=\"button\" class=\"tab-btn\" role=\"tab\" id=\"tab-gallery\" aria-selected=\"false\" aria-controls=\"panel-gallery\" data-tab=\"gallery\">配图 <span class=\"tab-count\">{total_figures}</span></button>"
        )
    parts.extend([
        f"<button type=\"button\" class=\"tab-btn\" role=\"tab\" id=\"tab-raw\" aria-selected=\"false\" aria-controls=\"panel-raw\" data-tab=\"raw\">原始记录 <span class=\"tab-count\">{raw_count}</span></button>",
        "</div></nav>",
        "<main class=\"content\">",
    ])
    for index, tab in enumerate(ai_tabs):
        active = index == 0
        parts.append(
            f"<section class=\"tab-panel{' is-active' if active else ''}\" id=\"panel-{tab['key']}\" role=\"tabpanel\" aria-labelledby=\"tab-{tab['key']}\" data-panel=\"{tab['key']}\">{tab['html']}</section>"
        )
    if total_figures:
        parts.append("<section class=\"tab-panel\" id=\"panel-gallery\" role=\"tabpanel\" aria-labelledby=\"tab-gallery\" data-panel=\"gallery\">")
        parts.append("<section class=\"section\"><h2>配图</h2><p class=\"other-note\">共 " + str(total_figures) + " 张配图，按文档出现顺序编号；点击可放大，点击「在纪要中查看」可跳到对应位置。</p>")
        parts.append(_render_gallery(all_figures, target_tab_for))
        parts.append("</section></section>")
    parts.append("<section class=\"tab-panel\" id=\"panel-raw\" role=\"tabpanel\" aria-labelledby=\"tab-raw\" data-panel=\"raw\">")
    parts.append("<section class=\"section\"><h2>原始记录</h2><p class=\"other-note\">以下按时间顺序保留本场纪要的全部用户输入，未做改写；插图缩略图与正文共用同一份内嵌图片。</p>")
    parts.append(_render_raw_messages(raw_messages, target_tab_for))
    parts.append("</section></section>")
    parts.extend([
        "</main>",
        f"<footer class=\"foot\"><span>由 WhimNote 导出 · AI 编排（{_e(layout_label)}）· 共 {head_seq} 条记录 · {total_figures} 张配图 · 原始记录见最后</span><span>内容由大模型辅助编排，请以原始记录为准；本文件已内嵌图片，可离线分享或打印。</span></footer>",
        "</div>",
        "<div class=\"lightbox\" id=\"lightbox\" role=\"dialog\" aria-modal=\"true\" aria-label=\"图片预览\">",
        "<div class=\"lightbox-inner\"><button type=\"button\" class=\"lightbox-close\" aria-label=\"关闭预览\">×</button><img id=\"lightbox-img\" alt=\"\"><div class=\"lightbox-caption\" id=\"lightbox-caption\"></div></div>",
        "</div>",
        "<noscript><style>.tab-panel{display:block!important}.tabbar{display:none!important}img[data-clone]{display:none!important}</style><div class=\"shell\"><div class=\"content\">此文档的标签页与图片放大需要 JavaScript；已为你展开全部文字内容。</div></div></noscript>",
        f"<script>{_SCRIPT}</script>",
        "</body>",
        "</html>",
    ])
    return "\n".join(parts)
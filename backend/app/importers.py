"""URL 剪藏与文档正文抽取（标准库 + pypdf）。

对外接口：
- ImportUrlError：URL 校验 / 抓取 / 抽取失败的统一异常
- validate_url：校验并规范化 URL（默认拒绝私网 / 本机地址）
- fetch_url：异步抓取 URL 并抽取正文
- extract_readable：从 HTML 中抽取标题、正文与摘要（基于 html.parser 的轻量 DOM）
- extract_document：抽取 DOCX / PDF 正文（其余类型 skipped）

仅依赖 Python 标准库与已安装的 pypdf，不依赖 BeautifulSoup / trafilatura。
"""

from __future__ import annotations

import io
import ipaddress
import logging
import re
import socket
import time
import zipfile
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit, urlunsplit

import httpx

try:  # pypdf 为可选依赖：缺失时 PDF 解析返回 failed，不影响其它功能。
    from pypdf import PdfReader
except Exception:  # pragma: no cover - 环境缺包时的兜底
    PdfReader = None  # type: ignore[assignment]

logger = logging.getLogger("whimnote.importers")

DEFAULT_USER_AGENT = "WhimNote/0.5.1 (+URL importer)"
MAX_URL_LENGTH = 4096
TRUNCATION_MARKER = "\n\n…（已截断）"
PDF_MAX_PAGES = 200
DOCX_MAX_XML_BYTES = 80 * 1024 * 1024


class ImportUrlError(RuntimeError):
    """URL 导入失败的统一异常；API 层可直接使用 error_type / status_code / hint。"""

    def __init__(
        self,
        message: str,
        error_type: str = "invalid_url",
        status_code: int = 400,
        hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.error_type = str(error_type or "invalid_url")
        self.status_code = int(status_code)
        self.hint = hint


# ---------------------------------------------------------------------------
# URL 校验
# ---------------------------------------------------------------------------

_LOCAL_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata",
    "metadata.google.internal",
}


def _ip_is_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or not ip.is_global
    )


def _ensure_public_host(host: str, port: int) -> None:
    if host in _LOCAL_HOSTNAMES or host.endswith(".localhost") or host.endswith(".local"):
        raise ImportUrlError(
            "该链接指向本机或内网地址，已拒绝访问以保护本地数据",
            error_type="invalid_url",
            status_code=400,
            hint="出于安全考虑，无法收藏内网或本机链接。",
        )
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError) as exc:
        raise ImportUrlError(
            f"无法解析链接域名：{host}",
            error_type="invalid_url",
            status_code=400,
            hint="请检查链接是否拼写正确，或该站点当前无法访问。",
        ) from exc
    if not infos:
        raise ImportUrlError(
            f"无法解析链接域名：{host}",
            error_type="invalid_url",
            status_code=400,
            hint="请检查链接是否拼写正确，或该站点当前无法访问。",
        )
    for info in infos:
        address = str(info[4][0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            continue
        if _ip_is_blocked(ip):
            raise ImportUrlError(
                "该链接指向本机或内网地址，已拒绝访问以保护本地数据",
                error_type="invalid_url",
                status_code=400,
                hint="出于安全考虑，无法收藏内网或本机链接。",
            )


def validate_url(url: str, *, allow_private: bool = False) -> str:
    """校验并规范化 URL：仅 http/https、不允许用户名密码、去除 fragment。

    allow_private=True 时跳过域名解析与私网拦截（测试 / 可信内网环境使用）。
    """
    raw = url.strip() if isinstance(url, str) else ""
    if not raw:
        raise ImportUrlError(
            "请输入要收藏的链接",
            error_type="invalid_url",
            status_code=400,
            hint="示例：https://example.com/article",
        )
    if len(raw) > MAX_URL_LENGTH:
        raise ImportUrlError(
            "链接过长，请使用较短的公开链接",
            error_type="invalid_url",
            status_code=400,
        )
    if any(ord(ch) < 32 for ch in raw):
        raise ImportUrlError(
            "链接中包含非法控制字符，请检查后重试",
            error_type="invalid_url",
            status_code=400,
        )
    try:
        parts = urlsplit(raw)
    except ValueError as exc:
        raise ImportUrlError(
            "链接格式不正确，请检查后重试",
            error_type="invalid_url",
            status_code=400,
        ) from exc
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ImportUrlError(
            "仅支持 http/https 链接",
            error_type="invalid_url",
            status_code=400,
            hint="示例：https://example.com/article",
        )
    if not parts.hostname:
        raise ImportUrlError(
            "链接缺少有效的主机名，请检查后重试",
            error_type="invalid_url",
            status_code=400,
        )
    if parts.username is not None or parts.password is not None:
        raise ImportUrlError(
            "链接不能包含用户名或密码",
            error_type="invalid_url",
            status_code=400,
            hint="请去掉链接中的账号信息后重试。",
        )
    try:
        port = parts.port
    except ValueError as exc:
        raise ImportUrlError(
            "链接端口无效，请检查后重试",
            error_type="invalid_url",
            status_code=400,
        ) from exc
    host = parts.hostname.strip().rstrip(".").lower()
    if not host:
        raise ImportUrlError(
            "链接缺少有效的主机名，请检查后重试",
            error_type="invalid_url",
            status_code=400,
        )
    try:
        host = host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ImportUrlError(
            "链接域名无效，请检查后重试",
            error_type="invalid_url",
            status_code=400,
        ) from exc
    default_port = 443 if scheme == "https" else 80
    host_part = f"[{host}]" if ":" in host else host
    if port and port != default_port:
        host_part = f"{host_part}:{port}"
    normalized = urlunsplit((scheme, host_part, parts.path or "", parts.query, ""))
    if not allow_private:
        _ensure_public_host(host, port or default_port)
    return normalized


# ---------------------------------------------------------------------------
# HTML 正文抽取：轻量 DOM
# ---------------------------------------------------------------------------

_VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "param", "source", "track", "wbr",
}
_BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "body", "caption", "dd", "details",
    "dialog", "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer", "form",
    "h1", "h2", "h3", "h4", "h5", "h6", "header", "hgroup", "hr", "html", "li", "main",
    "nav", "ol", "p", "pre", "section", "summary", "table", "tbody", "td", "tfoot",
    "th", "thead", "tr", "ul",
}
_NOISE_TAGS = {
    "script", "style", "noscript", "svg", "iframe", "form", "nav", "header", "footer",
    "aside", "button", "select", "textarea", "template", "option", "optgroup", "canvas",
    "object", "embed", "dialog", "menu", "input", "link", "meta", "title", "base",
    "audio", "video", "source", "track", "map", "area", "progress", "meter",
}
_NOISE_ROLES = {
    "navigation", "banner", "contentinfo", "complementary", "search", "dialog",
    "alertdialog", "menu", "menubar", "toolbar",
}
_CANDIDATE_KEYWORDS = ("article", "content", "post", "entry", "main", "正文")
_CANDIDATE_PENALTIES = (
    "comment", "comments", "sidebar", "footer", "nav", "navbar", "menu", "breadcrumb",
    "related", "recommend", "share", "social", "advert", "advertisement", "banner",
    "popup", "modal", "subscribe", "newsletter", "copyright", "pagination", "pager",
    "widget", "meta", "tag", "tags", "author", "byline", "toolbar", "login", "search",
)
_TEXT_BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "pre", "td", "th"}
_PARA_BREAK = "\ue000"
_LINE_BREAK = "\ue001"
_PRE_BLOCK = "\ue002"


class _Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: dict[str, str] | None = None, parent: "_Node | None" = None) -> None:
        self.tag = tag
        self.attrs: dict[str, str] = attrs or {}
        self.children: list[Any] = []
        self.parent = parent


class _DOMBuilder(HTMLParser):
    """容错的轻量 HTML DOM 构建器：自动闭合常见未闭合块（p/li/td/tr 等）。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("#document")
        self.stack: list[_Node] = [self.root]

    def _attrs(self, attrs: list[tuple[str, str | None]]) -> dict[str, str]:
        result: dict[str, str] = {}
        for key, value in attrs:
            if not key:
                continue
            lowered = key.lower()
            if lowered not in result:
                result[lowered] = value or ""
        return result

    def _auto_close(self, tag: str) -> None:
        # 常见可省略结束标签的块：遇到新块时自动闭合。
        while len(self.stack) > 1:
            top = self.stack[-1].tag
            if tag in _BLOCK_TAGS and top == "p":
                self.stack.pop()
                continue
            if tag == "li" and top == "li":
                self.stack.pop()
                continue
            if tag in ("dt", "dd") and top in ("dt", "dd"):
                self.stack.pop()
                continue
            if tag == "tr" and top in ("td", "th", "tr"):
                self.stack.pop()
                continue
            if tag in ("td", "th") and top in ("td", "th"):
                self.stack.pop()
                continue
            if tag in ("thead", "tbody", "tfoot") and top in ("td", "th", "tr", "thead", "tbody", "tfoot"):
                self.stack.pop()
                continue
            if tag == "option" and top == "option":
                self.stack.pop()
                continue
            break

    def _push(self, tag: str, attrs: list[tuple[str, str | None]]) -> _Node:
        tag = tag.lower()
        self._auto_close(tag)
        node = _Node(tag, self._attrs(attrs), self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in _VOID_TAGS:
            self.stack.append(node)
        return node

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._push(tag, attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._push(tag, attrs)
        if self.stack and self.stack[-1].tag == tag.lower() and tag.lower() not in _VOID_TAGS:
            self.stack.pop()

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _VOID_TAGS:
            return
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data: str) -> None:
        if not data:
            return
        parent = self.stack[-1]
        if parent.children and isinstance(parent.children[-1], str):
            parent.children[-1] += data
        else:
            parent.children.append(data)

    def handle_comment(self, data: str) -> None:  # noqa: D401 - 忽略注释
        return

    def handle_decl(self, decl: str) -> None:
        return

    def handle_pi(self, data: str) -> None:
        return

    def unknown_decl(self, data: str) -> None:
        return


def _iter_nodes(node: _Node) -> Iterator[_Node]:
    yield node
    for child in node.children:
        if not isinstance(child, str):
            yield from _iter_nodes(child)


def _raw_text(node: _Node, br: str = " ") -> str:
    out: list[str] = []
    for child in node.children:
        if isinstance(child, str):
            out.append(child)
        elif child.tag == "br":
            out.append(br)
        else:
            out.append(_raw_text(child, br))
    return "".join(out)


def _clean_inline(text: str) -> str:
    return re.sub(r"[\s\u00a0\u3000]+", " ", text or "").strip()


def _first_tag(root: _Node, tag: str) -> _Node | None:
    for node in _iter_nodes(root):
        if node.tag == tag:
            return node
    return None


def _class_tokens(attrs: dict[str, str]) -> list[str]:
    raw = f"{attrs.get('class', '')} {attrs.get('id', '')}".lower()
    return [token for token in re.split(r"[^0-9a-zA-Z\u4e00-\u9fff]+", raw) if token]


def _has_content_keyword(attrs: dict[str, str]) -> bool:
    tokens = _class_tokens(attrs)
    return any(keyword in token for token in tokens for keyword in _CANDIDATE_KEYWORDS)


def _candidate_bonus(node: _Node) -> int:
    if node.tag == "article":
        return 300
    if node.tag == "main":
        return 240
    role = (node.attrs.get("role") or "").strip().lower()
    if role in ("main", "article"):
        return 180
    tokens = _class_tokens(node.attrs)
    if any(keyword in token for token in tokens for keyword in _CANDIDATE_KEYWORDS):
        if any(penalty in token for token in tokens for penalty in _CANDIDATE_PENALTIES):
            return 0
        return 80
    return 0


def _is_hidden(node: _Node) -> bool:
    attrs = node.attrs
    if "hidden" in attrs:
        return True
    if (attrs.get("aria-hidden") or "").strip().lower() == "true":
        return True
    style = (attrs.get("style") or "").replace(" ", "").lower()
    if "display:none" in style or "visibility:hidden" in style:
        return True
    return False


def _prune(node: _Node) -> None:
    kept: list[Any] = []
    for child in node.children:
        if isinstance(child, str):
            kept.append(child)
            continue
        if child.tag in _NOISE_TAGS:
            continue
        if _is_hidden(child):
            continue
        if (child.attrs.get("role") or "").strip().lower() in _NOISE_ROLES:
            continue
        _prune(child)
        kept.append(child)
    node.children = kept


def _extract_text(root: _Node) -> str:
    """按块级结构渲染可见文本：段落/标题/引用之间空行，列表项/表格行之间换行。"""
    parts: list[str] = []

    def clean_raw(value: str) -> str:
        return (
            value.replace("\xa0", " ")
            .replace(_PARA_BREAK, "")
            .replace(_LINE_BREAK, "")
            .replace(_PRE_BLOCK, "")
        )

    def walk(node: _Node) -> None:
        for child in node.children:
            if isinstance(child, str):
                parts.append(re.sub(r"\s+", " ", clean_raw(child)))
                continue
            tag = child.tag
            if tag == "br":
                parts.append(_LINE_BREAK)
            elif tag == "pre":
                raw = clean_raw(_raw_text(child, "\n")).strip("\n")
                parts.append(_PARA_BREAK)
                parts.append(_PRE_BLOCK + raw)
                parts.append(_PARA_BREAK)
            elif tag == "li":
                parts.append(_LINE_BREAK)
                walk(child)
                parts.append(_LINE_BREAK)
            elif tag == "tr":
                parts.append(_LINE_BREAK)
                walk(child)
                parts.append(_LINE_BREAK)
            elif tag in ("td", "th"):
                walk(child)
                parts.append(" ")
            elif tag in _BLOCK_TAGS:
                parts.append(_PARA_BREAK)
                walk(child)
                parts.append(_PARA_BREAK)
            else:
                walk(child)

    walk(root)
    raw = "".join(parts)
    blocks: list[str] = []
    for chunk in raw.split(_PARA_BREAK):
        chunk = chunk.strip("\n")
        if not chunk.strip():
            continue
        if chunk.startswith(_PRE_BLOCK):
            code = chunk[len(_PRE_BLOCK):].strip("\n")
            code_lines = [line.rstrip() for line in code.split("\n")]
            while code_lines and not code_lines[0].strip():
                code_lines.pop(0)
            while code_lines and not code_lines[-1].strip():
                code_lines.pop()
            if code_lines:
                blocks.append("\n".join(code_lines))
            continue
        lines: list[str] = []
        for line in chunk.split(_LINE_BREAK):
            cleaned = re.sub(r"[ \t\u3000]+", " ", line).strip()
            if cleaned:
                lines.append(cleaned)
        if lines:
            blocks.append("\n".join(lines))
    return "\n\n".join(blocks).strip()


def _meta_content(root: _Node, keys: set[str]) -> str:
    for node in _iter_nodes(root):
        if node.tag != "meta":
            continue
        prop = (node.attrs.get("property") or node.attrs.get("name") or "").strip().lower()
        if prop in keys:
            content = _clean_inline(node.attrs.get("content") or "")
            if content:
                return content
    return ""


def _clean_title(title: str) -> str:
    """清理 <title> 的常见站点后缀（如「文章标题 - 网站名」「文章标题_站点」）。"""
    text = _clean_inline(title)
    if not text:
        return ""
    parts = [part.strip() for part in re.split(r"\s*[|｜_]\s*|\s+[-–—·•]\s+|\s+::\s+", text) if part.strip()]
    if len(parts) >= 2:
        first, last = parts[0], parts[-1]
        if 2 <= len(first) <= 120 and 1 <= len(last) <= 24 and first != last:
            return first
    return text


def _pick_h1(root: _Node) -> str:
    fallback = ""
    for node in _iter_nodes(root):
        if node.tag != "h1":
            continue
        text = _clean_inline(_raw_text(node))
        if not text:
            continue
        parent = node.parent
        inside_main = False
        while parent is not None:
            if parent.tag in ("article", "main") or (parent.attrs.get("role") or "").strip().lower() in ("main", "article"):
                inside_main = True
                break
            if _has_content_keyword(parent.attrs):
                inside_main = True
                break
            parent = parent.parent
        if inside_main:
            return text
        if not fallback:
            fallback = text
    return fallback


def _extract_title(root: _Node) -> str:
    og_title = _meta_content(root, {"og:title"})
    if og_title:
        return og_title
    h1 = _pick_h1(root)
    if h1:
        return h1
    for node in _iter_nodes(root):
        if node.tag == "title":
            cleaned = _clean_title(_raw_text(node, " "))
            if cleaned:
                return cleaned
    return ""


def _candidate_score(node: _Node, text: str) -> float:
    length = len(text)
    if length <= 0:
        return 0.0
    blocks = sum(1 for child in _iter_nodes(node) if child is not node and child.tag in _TEXT_BLOCK_TAGS)
    link_length = sum(len(_extract_text(link)) for link in _iter_nodes(node) if link.tag == "a")
    density = link_length / max(1, length)
    score = float(length) + blocks * 40.0 + _candidate_bonus(node)
    if density > 0.5:
        score *= max(0.15, 1.0 - density)
    return score


def _choose_content(root: _Node) -> _Node:
    body = _first_tag(root, "body") or root
    candidates: list[_Node] = []
    for node in _iter_nodes(root):
        if node is root or node.tag in ("html", "head", "body"):
            continue
        if _candidate_bonus(node) > 0:
            candidates.append(node)
    if not candidates:
        return body
    scored: list[tuple[float, _Node, str]] = []
    for node in candidates:
        text = _extract_text(node)
        if text:
            scored.append((_candidate_score(node, text), node, text))
    if not scored:
        return body
    scored.sort(key=lambda item: item[0], reverse=True)
    _score, best_node, best_text = scored[0]
    body_text = _extract_text(body)
    if len(best_text) >= 30 and (not body_text or len(best_text) * 6 >= len(body_text)):
        return best_node
    return body


def _make_excerpt(text: str, limit: int = 160) -> str:
    flat = re.sub(r"\s+", " ", text or "").strip()
    if len(flat) <= limit:
        return flat
    return flat[:limit].rstrip() + "…"


def _truncate_text(text: str, max_chars: int) -> tuple[str, bool]:
    """截断到 max_chars 以内，优先在句末/段落边界处截断并追加清晰标记。"""
    if max_chars is None or max_chars <= 0 or len(text) <= max_chars:
        return text, False
    marker = TRUNCATION_MARKER
    if max_chars <= len(marker) + 4:
        return text[:max_chars], True
    budget = max(1, max_chars - len(marker))
    head = text[:budget]
    window_start = max(0, int(budget * 0.6))
    cut = -1
    for index in range(len(head) - 1, window_start - 1, -1):
        if head[index] in "。！？!?.;；…\n":
            cut = index + 1
            break
    if cut > 0:
        head = head[:cut]
    result = head.rstrip() + marker
    if len(result) > max_chars:
        result = result[:max_chars]
    return result, True


def extract_readable(html: str, base_url: str = "") -> dict[str, str]:
    """从 HTML 抽取标题、正文与摘要；无正文时返回空 text（由 fetch_url 报 empty_content）。"""
    empty = {"title": "", "text": "", "excerpt": ""}
    if not isinstance(html, str) or not html.strip():
        return empty
    builder = _DOMBuilder()
    try:
        builder.feed(html)
        builder.close()
    except Exception:  # noqa: BLE001 - 容错：尽量使用已解析部分
        logger.warning("HTML 解析遇到异常，将使用已解析的部分", exc_info=True)
    root = builder.root
    title = _extract_title(root)
    _prune(root)
    chosen = _choose_content(root)
    text = _extract_text(chosen)
    if not text.strip():
        return {"title": title, "text": "", "excerpt": ""}
    return {"title": title, "text": text, "excerpt": _make_excerpt(text, 160)}


# ---------------------------------------------------------------------------
# URL 抓取
# ---------------------------------------------------------------------------

def _header_value(headers: Any, name: str) -> str:
    if not headers:
        return ""
    try:
        value = headers.get(name)
    except Exception:  # noqa: BLE001
        value = None
    if value is None:
        try:
            for key, item in headers.items():
                if str(key).lower() == name.lower():
                    return str(item)
        except Exception:  # noqa: BLE001
            return ""
        return ""
    return str(value)


_CHARSET_RE = re.compile(r"charset\s*=\s*[\"']?([a-zA-Z0-9_\-:.]+)", re.I)
_META_CHARSET_RE = re.compile(rb"<meta[^>]+charset\s*=\s*[\"']?([a-zA-Z0-9_\-:.]+)", re.I)


def _decode_body(data: bytes, content_type: str = "", *, html_hint: bool = False) -> str:
    charset = ""
    match = _CHARSET_RE.search(content_type or "")
    if match:
        charset = match.group(1).strip().lower()
    if not charset and html_hint:
        meta_match = _META_CHARSET_RE.search(data[:4096])
        if meta_match:
            charset = meta_match.group(1).decode("ascii", "ignore").lower()
    if charset in ("gb2312", "gbk", "gb_2312-80", "x-gbk"):
        charset = "gb18030"
    encodings: list[str] = []
    if charset:
        encodings.append(charset)
    encodings.extend(["utf-8-sig", "gb18030"])
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def _normalize_plain_text(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ").replace("\ufeff", "")
    lines = [re.sub(r"[ \t\u3000]+", " ", line).rstrip() for line in text.split("\n")]
    result = "\n".join(lines)
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result.strip()


def _plain_text_title(text: str) -> str:
    for line in text.split("\n"):
        candidate = line.strip()
        if not candidate:
            continue
        candidate = re.sub(r"^#{1,6}\s*", "", candidate).strip()
        if not candidate:
            continue
        if len(candidate) > 80:
            candidate = candidate[:80].rstrip()
        return candidate
    return ""


def _fallback_title(url: str) -> str:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        host = ""
    if host.startswith("www."):
        host = host[4:]
    return host or "网页收藏"


async def fetch_url(
    url: str,
    *,
    timeout: float = 20.0,
    max_chars: int = 30000,
    max_bytes: float = 3 * 1024 * 1024,
    allow_private: bool = False,
    user_agent: str | None = None,
) -> dict[str, Any]:
    """抓取 URL 并返回正文；HTML 走 extract_readable，纯文本直接规范化。"""
    normalized = validate_url(url, allow_private=allow_private)
    agent = (user_agent or "").strip() or DEFAULT_USER_AGENT
    headers = {
        "User-Agent": agent,
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
    }
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=timeout, headers=headers) as client:
            response = await client.get(normalized)
    except ImportUrlError:
        raise
    except httpx.TimeoutException as exc:
        raise ImportUrlError(
            f"抓取链接超时（超过 {float(timeout):g} 秒）",
            error_type="timeout",
            status_code=502,
            hint="请检查网络连接，或稍后重试。",
        ) from exc
    except httpx.TooManyRedirects as exc:
        raise ImportUrlError(
            "链接重定向次数过多，无法抓取",
            error_type="fetch_failed",
            status_code=502,
            hint="请确认链接指向的是最终页面。",
        ) from exc
    except httpx.HTTPError as exc:
        raise ImportUrlError(
            "抓取链接失败：网络请求异常",
            error_type="fetch_failed",
            status_code=502,
            hint="请确认链接可公开访问，或稍后重试。",
        ) from exc
    except Exception as exc:  # noqa: BLE001 - 抓取阶段的未知网络异常统一归类
        raise ImportUrlError(
            f"抓取链接失败：{exc}" if str(exc).strip() else "抓取链接失败：网络请求异常",
            error_type="fetch_failed",
            status_code=502,
            hint="请确认链接可公开访问，或稍后重试。",
        ) from exc

    status_value = getattr(response, "status_code", None)
    status_code = int(status_value) if status_value is not None else 200
    if status_code >= 400:
        raise ImportUrlError(
            f"抓取链接失败（HTTP {status_code}）",
            error_type="http_error",
            status_code=502,
            hint="目标站点返回错误，请确认链接仍然有效，或稍后重试。",
        )

    raw_final_url = getattr(response, "url", None)
    final_url = normalized
    if raw_final_url is not None and str(raw_final_url).strip():
        final_url = validate_url(str(raw_final_url), allow_private=allow_private)

    header_value = _header_value(getattr(response, "headers", None), "content-type")
    media_type = (header_value.split(";", 1)[0] or "").strip().lower()

    content: Any = getattr(response, "content", None)
    if content is None:
        text_value = getattr(response, "text", None)
        if text_value is None:
            content = b""
        elif isinstance(text_value, str):
            content = text_value.encode("utf-8")
        else:
            content = bytes(text_value)
    if isinstance(content, str):
        content = content.encode("utf-8")
    data = bytes(content or b"")

    if max_bytes is not None and max_bytes > 0 and len(data) > max_bytes:
        if max_bytes >= 1024 * 1024:
            limit_text = f"{max_bytes / (1024 * 1024):g} MB"
        else:
            limit_text = f"{max_bytes / 1024:g} KB"
        raise ImportUrlError(
            f"页面内容超过 {limit_text} 上限，暂不收藏",
            error_type="too_large",
            status_code=502,
            hint="可尝试更精简的页面，或调大服务端 URL 导入大小上限。",
        )

    is_html = media_type in ("text/html", "application/xhtml+xml")
    is_text = bool(media_type) and media_type.startswith("text/") and not is_html
    if not is_html and not is_text:
        if not media_type or media_type == "application/octet-stream":
            head = data[:2048].lstrip().lower()
            if re.search(rb"<(?:!doctype\s+html|html|head|body|article|main|div|p|h[1-6])\b", head):
                is_html = True
                media_type = media_type or "text/html"
            elif media_type == "application/octet-stream" or b"\x00" in data[:2048]:
                raise ImportUrlError(
                    f"暂不支持该链接类型（{media_type or '未知类型'}），仅支持网页和纯文本",
                    error_type="unsupported_content",
                    status_code=400,
                    hint="该链接可能是文件或图片，可尝试用浏览器打开后复制正文。",
                )
            else:
                is_text = True
                media_type = media_type or "text/plain"
        else:
            raise ImportUrlError(
                f"暂不支持该链接类型（{media_type or '未知类型'}），仅支持网页和纯文本",
                error_type="unsupported_content",
                status_code=400,
                hint="该链接可能是 PDF、图片或其它文件，可尝试用浏览器打开后复制正文。",
            )

    decoded = _decode_body(data, header_value, html_hint=is_html)
    if is_html:
        extracted = extract_readable(decoded, base_url=final_url)
        body_text = extracted.get("text") or ""
        title = extracted.get("title") or ""
        if not body_text.strip():
            raise ImportUrlError(
                "未能从页面提取到正文内容，可能是需要登录或由脚本渲染的页面",
                error_type="empty_content",
                status_code=502,
                hint="可尝试用浏览器打开后复制正文，或换一个来源链接。",
            )
    else:
        body_text = _normalize_plain_text(decoded)
        if not body_text.strip():
            raise ImportUrlError(
                "链接内容为空，未能提取到正文",
                error_type="empty_content",
                status_code=502,
                hint="请确认链接指向包含文字的页面。",
            )
        title = _plain_text_title(body_text)

    truncated = False
    limit = int(max_chars) if max_chars is not None else 0
    if limit > 0 and len(body_text) > limit:
        body_text, truncated = _truncate_text(body_text, limit)
    title = _clean_inline(title)[:200] or _fallback_title(final_url)
    excerpt = _make_excerpt(body_text, 160)
    return {
        "url": normalized,
        "final_url": final_url,
        "title": title,
        "text": body_text,
        "excerpt": excerpt,
        "chars": len(body_text),
        "truncated": truncated,
        "content_type": media_type,
        "status_code": status_code,
        "fetched_at": int(time.time()),
    }


# ---------------------------------------------------------------------------
# 文档正文抽取：DOCX / PDF
# ---------------------------------------------------------------------------

def _docx_result(parse_status: str, text: str = "", parse_error: str = "") -> dict[str, str]:
    return {"parse_status": parse_status, "text_content": text, "parse_error": parse_error}


def _local_name(tag: Any) -> str:
    return str(tag).rsplit("}", 1)[-1]


def _collect_run_text(node: Any, parts: list[str]) -> None:
    for child in node:
        local = _local_name(child.tag)
        if local == "t":
            parts.append(child.text or "")
        elif local == "tab":
            parts.append("\t")
        elif local in ("br", "cr"):
            parts.append("\n")
        elif local == "noBreakHyphen":
            parts.append("-")
        elif local in ("pPr", "rPr", "tblPr", "tblGrid", "sectPr", "del", "delText", "instrText"):
            continue
        else:
            _collect_run_text(child, parts)


def _docx_paragraph_text(paragraph: Any) -> str:
    parts: list[str] = []
    _collect_run_text(paragraph, parts)
    return "".join(parts).replace("\xa0", " ").strip()


def _docx_table_lines(table: Any) -> list[str]:
    lines: list[str] = []
    for row in table:
        if _local_name(row.tag) != "tr":
            continue
        cells: list[str] = []
        for cell in row:
            if _local_name(cell.tag) != "tc":
                continue
            cell_lines: list[str] = []
            _docx_collect_lines(cell, cell_lines)
            cell_text = " ".join(line.strip() for line in cell_lines if line.strip())
            cells.append(cell_text)
        if any(cell.strip() for cell in cells):
            lines.append(" | ".join(cells))
    return lines


def _docx_collect_lines(container: Any, lines: list[str]) -> None:
    for child in container:
        local = _local_name(child.tag)
        if local == "p":
            text = _docx_paragraph_text(child)
            if text:
                lines.append(text)
        elif local == "tbl":
            lines.extend(_docx_table_lines(child))
        elif local in ("tblPr", "tblGrid", "sectPr", "pPr", "rPr"):
            continue
        else:
            _docx_collect_lines(child, lines)


def _extract_docx_text(data: bytes, max_chars: int) -> dict[str, str]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        return _docx_result("failed", parse_error="文件不是有效的 DOCX 文档（无法解压，可能已损坏）")
    with archive:
        names = set(archive.namelist())
        if "word/document.xml" not in names:
            return _docx_result(
                "failed",
                parse_error="DOCX 文档缺少正文文件 word/document.xml，可能不是有效的 Word 文档",
            )
        try:
            info = archive.getinfo("word/document.xml")
            if info.file_size > DOCX_MAX_XML_BYTES:
                return _docx_result("failed", parse_error="DOCX 文档正文过大，无法提取")
            xml_bytes = archive.read("word/document.xml")
        except (zipfile.BadZipFile, OSError, RuntimeError, ValueError) as exc:
            return _docx_result("failed", parse_error="DOCX 文档正文读取失败，文件可能已损坏")
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return _docx_result("failed", parse_error="DOCX 文档结构损坏，无法解析正文")
    except Exception:  # noqa: BLE001
        return _docx_result("failed", parse_error="DOCX 文档解析失败，无法提取正文")
    body = None
    for node in root.iter():
        if _local_name(node.tag) == "body":
            body = node
            break
    if body is None:
        return _docx_result("failed", parse_error="DOCX 文档缺少正文内容（body）")
    lines: list[str] = []
    _docx_collect_lines(body, lines)
    text = "\n".join(line for line in lines if line.strip()).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    if not text:
        return _docx_result("skipped", parse_error="未提取到文本（文档可能为空或仅包含图片）")
    truncated = False
    if max_chars and max_chars > 0 and len(text) > max_chars:
        text, truncated = _truncate_text(text, int(max_chars))
    return _docx_result("parsed", text, "")


def _extract_pdf_text(data: bytes, max_chars: int) -> dict[str, str]:
    if PdfReader is None:
        return _docx_result("failed", parse_error="未安装 PDF 解析组件 pypdf，无法提取正文")
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception:  # noqa: BLE001 - pypdf 对损坏 PDF 抛多种异常
        return _docx_result("failed", parse_error="PDF 文件损坏或无法读取（可能不是有效的 PDF）")
    try:
        encrypted = bool(getattr(reader, "is_encrypted", False))
        if encrypted:
            try:
                decrypted = reader.decrypt("")
            except Exception:  # noqa: BLE001
                decrypted = 0
            if not decrypted:
                return _docx_result("failed", parse_error="PDF 已加密，无法提取正文")
        try:
            total_pages = len(reader.pages)
        except Exception:  # noqa: BLE001
            return _docx_result("failed", parse_error="PDF 文件损坏或无法读取（页信息异常）")
        page_limit = max(1, int(PDF_MAX_PAGES))
        pages_to_read = min(total_pages, page_limit)
        page_texts: list[str] = []
        page_errors = 0
        for index in range(pages_to_read):
            try:
                page_text = reader.pages[index].extract_text() or ""
            except Exception:  # noqa: BLE001 - 单页异常不阻断整体
                page_errors += 1
                continue
            page_text = page_text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ").strip()
            if page_text:
                page_texts.append(page_text)
    except Exception:  # noqa: BLE001
        return _docx_result("failed", parse_error="PDF 文件解析失败，无法提取正文")
    if not page_texts:
        if page_errors and pages_to_read and page_errors >= pages_to_read:
            return _docx_result("failed", parse_error="PDF 文本提取失败（所有页面均无法解析）")
        return _docx_result(
            "skipped",
            parse_error="未提取到文本（可能是扫描版 PDF，暂不支持 OCR）",
        )
    text = "\n\n".join(page_texts).strip()
    notes: list[str] = []
    if total_pages > page_limit:
        notes.append(f"…（PDF 共 {total_pages} 页，仅提取前 {page_limit} 页）")
    if page_errors:
        notes.append(f"…（有 {page_errors} 页文本提取失败，已跳过）")
    truncated = False
    limit = int(max_chars) if max_chars else 0
    if limit > 0 and len(text) > limit:
        text, truncated = _truncate_text(text, limit)
    for note in notes:
        if note not in text:
            text = (text + "\n\n" + note) if text else note
    return _docx_result("parsed", text, "")


def extract_document(
    filename: str,
    mime: str,
    data: bytes,
    *,
    max_mb: float = 20.0,
    max_chars: int = 50000,
) -> dict[str, str]:
    """抽取 DOCX / PDF 正文；所有异常都转成 failed/skipped 结果，不向上抛。"""
    name = str(filename or "")
    mime_type = str(mime or "").split(";", 1)[0].strip().lower()
    extension = Path(name).suffix.lower().lstrip(".")
    try:
        payload = bytes(data or b"")
    except Exception:  # noqa: BLE001
        return _docx_result("failed", parse_error="文件数据无法读取")
    try:
        limit_mb = float(max_mb) if max_mb is not None else 0.0
    except (TypeError, ValueError):
        limit_mb = 20.0
    try:
        if limit_mb > 0 and len(payload) > limit_mb * 1024 * 1024:
            limit_text = f"{limit_mb:g}"
            return _docx_result(
                "failed",
                parse_error=f"文件超过正文抽取大小上限 {limit_text} MB，仅保留原件",
            )
    except Exception:  # noqa: BLE001
        pass
    kind = ""
    if extension == "pdf" or mime_type == "application/pdf":
        kind = "pdf"
    elif extension == "docx" or "wordprocessingml" in mime_type:
        kind = "docx"
    if not kind:
        return _docx_result("skipped", "", "")
    try:
        if kind == "docx":
            return _extract_docx_text(payload, int(max_chars or 0))
        return _extract_pdf_text(payload, int(max_chars or 0))
    except Exception:  # noqa: BLE001 - 兜底：任何解析异常都不得向上抛
        logger.warning("文档正文抽取失败（%s）", name, exc_info=True)
        if kind == "docx":
            return _docx_result("failed", parse_error="DOCX 文档解析失败，无法提取正文")
        return _docx_result("failed", parse_error="PDF 文件解析失败，无法提取正文")

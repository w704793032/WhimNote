"""importers 模块单测：URL 校验、HTML 正文抽取、fetch_url（mock httpx）、DOCX/PDF 抽取。"""

from __future__ import annotations

import asyncio
import io
import socket
import zipfile

import httpx
import pytest

from app import importers


# ---------------------------------------------------------------------------
# 辅助工具
# ---------------------------------------------------------------------------

class _FakeResponse:
    def __init__(
        self,
        content: bytes | str = b"",
        *,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        url: str = "https://example.com/article",
    ) -> None:
        self.content = content.encode("utf-8") if isinstance(content, str) else content
        self.status_code = status_code
        self.headers = headers if headers is not None else {"content-type": "text/html; charset=utf-8"}
        self.url = url


def _install_fake_client(monkeypatch, *, response=None, error: Exception | None = None):
    calls: list[dict] = []
    state = {"url": None}

    class _FakeAsyncClient:
        def __init__(self, **kwargs):
            calls.append(kwargs)
            self.kwargs = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info):
            return False

        async def get(self, url):
            state["url"] = url
            if error is not None:
                raise error
            return response

    monkeypatch.setattr(importers.httpx, "AsyncClient", _FakeAsyncClient)
    return calls, state


def _fetch(url: str = "https://example.com/article", **kwargs):
    kwargs.setdefault("allow_private", True)
    return asyncio.run(importers.fetch_url(url, **kwargs))


@pytest.fixture
def fake_dns(monkeypatch):
    """按主机名返回固定解析结果，避免测试访问真实 DNS。"""

    table = {
        "public.example": "93.184.216.34",
        "private.example": "10.0.0.8",
        "loopback.example": "127.0.0.1",
        "v6loop.example": "::1",
        "93.184.216.34": "93.184.216.34",
        "127.0.0.1": "127.0.0.1",
    }
    calls: list[tuple] = []

    def _fake_getaddrinfo(host, port, *args, **kwargs):
        calls.append((host, port))
        if host not in table:
            raise socket.gaierror("unknown host")
        address = table[host]
        if ":" in address:
            return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", (address, port or 0, 0, 0))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port or 0))]

    monkeypatch.setattr(importers.socket, "getaddrinfo", _fake_getaddrinfo)
    return calls


# ---------------------------------------------------------------------------
# URL 校验
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "ftp://example.com/file",
        "javascript:alert(1)",
        "file:///etc/passwd",
        "mailto:someone@example.com",
        "data:text/html,<h1>hi</h1>",
        "https:///only-path",
        "https://user:pass@example.com/a",
        "https://example.com:99999/a",
    ],
)
def test_validate_url_rejects_invalid(url):
    with pytest.raises(importers.ImportUrlError) as exc_info:
        importers.validate_url(url, allow_private=True)
    error = exc_info.value
    assert error.error_type == "invalid_url"
    assert error.status_code == 400
    assert str(error).strip()
    assert isinstance(error, RuntimeError)


def test_validate_url_normalizes():
    assert (
        importers.validate_url("  HTTPS://Example.COM/Path/To?q=1&x=2#fragment  ", allow_private=True)
        == "https://example.com/Path/To?q=1&x=2"
    )
    assert importers.validate_url("http://example.com:80/a", allow_private=True) == "http://example.com/a"
    assert importers.validate_url("http://127.0.0.1:8000/x#f", allow_private=True) == "http://127.0.0.1:8000/x"


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/x",
        "http://10.0.0.5/",
        "http://172.16.3.4/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/",
        "http://0.0.0.0/",
        "http://localhost:8080/x",
    ],
)
def test_validate_url_blocks_private_addresses(url):
    with pytest.raises(importers.ImportUrlError) as exc_info:
        importers.validate_url(url)
    assert exc_info.value.error_type == "invalid_url"
    assert exc_info.value.status_code == 400
    # allow_private=True 时跳过私网拦截（仅做格式校验）
    assert importers.validate_url(url, allow_private=True).startswith("http")


def test_validate_url_resolves_hostname(fake_dns):
    assert importers.validate_url("http://public.example/a#x") == "http://public.example/a"
    with pytest.raises(importers.ImportUrlError):
        importers.validate_url("http://private.example/a")
    with pytest.raises(importers.ImportUrlError):
        importers.validate_url("http://loopback.example/a")
    with pytest.raises(importers.ImportUrlError):
        importers.validate_url("http://v6loop.example/a")
    with pytest.raises(importers.ImportUrlError):
        importers.validate_url("http://unknown.example/a")
    # allow_private=True 不做 DNS 解析
    before = len(fake_dns)
    assert importers.validate_url("http://private.example/a", allow_private=True) == "http://private.example/a"
    assert len(fake_dns) == before


# ---------------------------------------------------------------------------
# extract_readable
# ---------------------------------------------------------------------------

SAMPLE_HTML = """<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>文章标题 - 示例站点</title>
  <meta property="og:title" content="OG 标题">
  <style>.ad { display: none; }</style>
</head>
<body>
  <nav><a href="/">首页</a><a href="/about">关于</a>导航菜单</nav>
  <header><p>站点页头</p></header>
  <article>
    <h1>正文 H1 标题</h1>
    <p>这是第一段正文，介绍主题背景。</p>
    <p>这是第二段正文，展开说明细节。</p>
    <h2>小标题</h2>
    <ul><li>列表项一</li><li>列表项二</li></ul>
    <blockquote>这是一段引用内容。</blockquote>
    <pre>def hello():
    print("hi")</pre>
  </article>
  <aside><p>侧栏推荐</p></aside>
  <footer><p>页脚版权</p></footer>
  <script>window.__secret = "script噪声";</script>
  <noscript>noscript 噪声</noscript>
  <div hidden>隐藏内容</div>
  <button>按钮文字</button>
</body>
</html>"""


def test_extract_readable_title_and_noise():
    result = importers.extract_readable(SAMPLE_HTML, base_url="https://example.com/a")
    assert result["title"] == "OG 标题"
    text = result["text"]
    assert "第一段正文" in text and "第二段正文" in text
    assert "列表项一" in text and "列表项二" in text
    assert "这是一段引用内容" in text
    assert 'print("hi")' in text
    # 块结构：段落/标题/引用之间空行；列表项之间换行
    assert "第一段正文，介绍主题背景。\n\n这是第二段正文" in text
    assert "列表项一\n列表项二" in text
    assert "\n\n小标题\n\n" in text
    for noise in ["导航菜单", "站点页头", "侧栏推荐", "页脚版权", "script噪声", "noscript 噪声", "隐藏内容", "按钮文字", "首页"]:
        assert noise not in text, f"噪声未移除：{noise}"
    assert result["excerpt"]
    assert len(result["excerpt"]) <= 161
    assert result["excerpt"].startswith("正文 H1 标题")


def test_extract_readable_title_priority_h1_then_title():
    html_h1 = "<html><head><title>标题 - 站点</title></head><body><header><h1>站点名</h1></header><article><h1>文章 H1</h1><p>正文内容。</p></article></body></html>"
    assert importers.extract_readable(html_h1)["title"] == "文章 H1"

    html_title = "<html><head><title>真正的标题 - 示例站点</title></head><body><article><p>正文内容。</p></article></body></html>"
    assert importers.extract_readable(html_title)["title"] == "真正的标题"

    html_pipe = "<html><head><title>真正的标题 | 示例站点</title></head><body><p>正文内容。</p></body></html>"
    assert importers.extract_readable(html_pipe)["title"] == "真正的标题"


def test_extract_readable_prefers_content_container():
    html = (
        "<html><body>"
        "<div class='post-content'><h1>正文</h1>"
        + "<p>真正的正文内容，包含足够多的文字来获得更高分数。这里再补充一些说明，使文本长度明显超过阈值。</p>" * 3
        + "</div>"
        + "<div class='widget'><p>这是无关推荐内容，不应该出现在抽取结果中。</p>" * 3 + "</div>"
        + "<div class='comments'><p>评论区内容也不应该出现。</p></div>"
        + "</body></html>"
    )
    result = importers.extract_readable(html)
    assert "真正的正文内容" in result["text"]
    assert "无关推荐内容" not in result["text"]
    assert "评论区内容" not in result["text"]


def test_extract_readable_role_main_and_body_fallback():
    html = (
        "<html><body><div id='top'><p>顶部无关文字</p></div>"
        "<div role='main'><p>role main 内部的主要正文内容，长度足够被识别为正文容器。</p>"
        "<p>第二段主要正文，也应当被保留下来。</p></div></body></html>"
    )
    result = importers.extract_readable(html)
    assert "role main 内部的主要正文内容" in result["text"]
    assert "顶部无关文字" not in result["text"]

    fragment = "<p>没有 body 和容器时也能抽取正文。</p><p>第二段。</p>"
    assert "没有 body 和容器" in importers.extract_readable(fragment)["text"]


def test_extract_readable_empty_content():
    result = importers.extract_readable("<html><head><title>只有标题</title></head><body><script>x()</script><nav>导航</nav></body></html>")
    assert result["text"] == ""
    assert result["excerpt"] == ""
    assert result["title"] == "只有标题"
    assert importers.extract_readable("") == {"title": "", "text": "", "excerpt": ""}


# ---------------------------------------------------------------------------
# fetch_url（mock httpx.AsyncClient）
# ---------------------------------------------------------------------------

def test_fetch_url_html_success(monkeypatch):
    response = _FakeResponse(
        SAMPLE_HTML,
        headers={"Content-Type": "text/html; charset=utf-8"},
        url="https://example.com/final",
    )
    calls, state = _install_fake_client(monkeypatch, response=response)
    result = _fetch("https://example.com/article#section", timeout=7.5, max_chars=5000, max_bytes=1024 * 1024)
    assert state["url"] == "https://example.com/article"
    assert len(calls) == 1
    assert calls[0]["follow_redirects"] is True
    assert calls[0]["timeout"] == 7.5
    assert "WhimNote" in calls[0]["headers"]["User-Agent"]
    assert result["url"] == "https://example.com/article"
    assert result["final_url"] == "https://example.com/final"
    assert result["title"] == "OG 标题"
    assert result["content_type"] == "text/html"
    assert result["status_code"] == 200
    assert result["chars"] == len(result["text"])
    assert result["truncated"] is False
    assert isinstance(result["fetched_at"], int)
    assert "第一段正文" in result["text"]
    assert result["excerpt"]
    for key in ("url", "final_url", "title", "text", "excerpt", "chars", "truncated", "content_type", "status_code", "fetched_at"):
        assert key in result


def test_fetch_url_plain_text(monkeypatch):
    body = "纯文本收藏标题\n\n第一段纯文本内容。\n\n\n第二段纯文本内容。"
    response = _FakeResponse(body, headers={"content-type": "text/plain; charset=utf-8"})
    _install_fake_client(monkeypatch, response=response)
    result = _fetch()
    assert result["title"] == "纯文本收藏标题"
    assert result["content_type"] == "text/plain"
    assert "第一段纯文本内容。" in result["text"]
    assert "第二段纯文本内容。" in result["text"]
    assert "\n\n\n" not in result["text"]
    assert result["truncated"] is False


def test_fetch_url_truncates_long_text_with_marker(monkeypatch):
    paragraphs = "".join(f"<p>第 {index} 段内容。" + "这是用于测试截断的较长文本，句子在此结束。" * 4 + "</p>" for index in range(40))
    response = _FakeResponse(f"<html><body><article>{paragraphs}</article></body></html>")
    _install_fake_client(monkeypatch, response=response)
    result = _fetch(max_chars=120)
    assert result["truncated"] is True
    assert len(result["text"]) <= 120
    assert result["chars"] == len(result["text"])
    assert result["text"].endswith("…（已截断）")
    assert result["text"].startswith("第 0 段内容。")
    assert len(result["excerpt"]) <= 161


def test_fetch_url_errors(monkeypatch):
    # 不支持的内容类型
    _install_fake_client(monkeypatch, response=_FakeResponse(b"%PDF-1.4", headers={"content-type": "application/pdf"}))
    with pytest.raises(importers.ImportUrlError) as exc_info:
        _fetch()
    assert exc_info.value.error_type == "unsupported_content"
    assert exc_info.value.status_code == 400

    # HTTP 错误
    _install_fake_client(monkeypatch, response=_FakeResponse("not found", status_code=404))
    with pytest.raises(importers.ImportUrlError) as exc_info:
        _fetch()
    assert exc_info.value.error_type == "http_error"
    assert exc_info.value.status_code == 502
    assert "404" in str(exc_info.value)

    # 超时
    _install_fake_client(monkeypatch, error=httpx.ReadTimeout("timed out"))
    with pytest.raises(importers.ImportUrlError) as exc_info:
        _fetch()
    assert exc_info.value.error_type == "timeout"
    assert exc_info.value.status_code == 502

    # 其它网络异常
    _install_fake_client(monkeypatch, error=httpx.ConnectError("connection refused"))
    with pytest.raises(importers.ImportUrlError) as exc_info:
        _fetch()
    assert exc_info.value.error_type == "fetch_failed"
    assert exc_info.value.status_code == 502


def test_fetch_url_empty_content(monkeypatch):
    _install_fake_client(monkeypatch, response=_FakeResponse("<html><body><script>only()</script></body></html>"))
    with pytest.raises(importers.ImportUrlError) as exc_info:
        _fetch()
    assert exc_info.value.error_type == "empty_content"
    assert exc_info.value.status_code == 502
    assert "正文" in str(exc_info.value)


def test_fetch_url_too_large(monkeypatch):
    _install_fake_client(monkeypatch, response=_FakeResponse(b"<html><body><p>" + b"x" * 500 + b"</p></body></html>"))
    with pytest.raises(importers.ImportUrlError) as exc_info:
        _fetch(max_bytes=100)
    assert exc_info.value.error_type == "too_large"
    assert exc_info.value.status_code == 502


def test_fetch_url_blocks_private_redirect(monkeypatch, fake_dns):
    response = _FakeResponse(
        "<html><body><article><p>内网管理页面，不应被抓取。</p></article></body></html>",
        url="http://127.0.0.1/admin",
    )
    calls, _state = _install_fake_client(monkeypatch, response=response)
    with pytest.raises(importers.ImportUrlError) as exc_info:
        asyncio.run(importers.fetch_url("http://93.184.216.34/redirect", allow_private=False))
    assert exc_info.value.error_type == "invalid_url"
    assert exc_info.value.status_code == 400
    # 初始校验通过后确实发起了请求，最终 URL 被拦截
    assert len(calls) == 1


def test_fetch_url_validates_before_request(monkeypatch):
    calls, _state = _install_fake_client(monkeypatch, response=_FakeResponse("<html><body><p>x</p></body></html>"))
    with pytest.raises(importers.ImportUrlError):
        asyncio.run(importers.fetch_url("http://127.0.0.1/x", allow_private=False))
    assert calls == []


# ---------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------

_WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _make_docx(paragraphs: list[str], table_rows: list[list[str]] | None = None) -> bytes:
    from xml.sax.saxutils import escape

    parts: list[str] = []
    for paragraph in paragraphs:
        parts.append(f'<w:p><w:r><w:t xml:space="preserve">{escape(paragraph)}</w:t></w:r></w:p>')
    if table_rows:
        rows = []
        for row in table_rows:
            cells = "".join(
                f'<w:tc><w:p><w:r><w:t xml:space="preserve">{escape(cell)}</w:t></w:r></w:p></w:tc>'
                for cell in row
            )
            rows.append(f"<w:tr>{cells}</w:tr>")
        parts.append("<w:tbl>" + "".join(rows) + "</w:tbl>")
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{_WORD_NS}"><w:body>' + "".join(parts) + "</w:body></w:document>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", document)
    return buffer.getvalue()


def test_extract_docx_paragraphs_and_table():
    data = _make_docx(["第一段正文", "第二段正文"], [["姓名", "部门"], ["张三", "研发"]])
    result = importers.extract_document(
        "会议记录.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        data,
    )
    assert result["parse_status"] == "parsed"
    assert result["parse_error"] == ""
    text = result["text_content"]
    assert "第一段正文" in text and "第二段正文" in text
    assert "第一段正文\n第二段正文" in text
    assert "姓名 | 部门" in text or ("姓名" in text and "部门" in text and "张三" in text)
    assert "张三" in text and "研发" in text


def test_extract_docx_broken_and_missing_body():
    result = importers.extract_document("bad.docx", "", b"this is not a zip")
    assert result["parse_status"] == "failed"
    assert "DOCX" in result["parse_error"]

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/other.xml", "<x/>")
    missing = importers.extract_document("missing.docx", "", buffer.getvalue())
    assert missing["parse_status"] == "failed"
    assert "word/document.xml" in missing["parse_error"]


def test_extract_docx_truncation_and_empty():
    long_doc = _make_docx(["甲乙丙丁戊己庚辛壬癸" * 20])
    limited = importers.extract_document("long.docx", "", long_doc, max_chars=30)
    assert limited["parse_status"] == "parsed"
    assert len(limited["text_content"]) <= 30
    assert "已截断" in limited["text_content"]

    empty_doc = _make_docx([])
    empty = importers.extract_document("empty.docx", "", empty_doc)
    assert empty["parse_status"] == "skipped"
    assert empty["text_content"] == ""


def test_extract_document_size_limit_and_unknown_type():
    oversized = importers.extract_document("big.pdf", "application/pdf", b"x" * 2048, max_mb=0.001)
    assert oversized["parse_status"] == "failed"
    assert "上限" in oversized["parse_error"]
    assert "仅保留原件" in oversized["parse_error"]

    unknown = importers.extract_document("a.bin", "application/octet-stream", b"hello")
    assert unknown == {"parse_status": "skipped", "text_content": "", "parse_error": ""}


# ---------------------------------------------------------------------------
# PDF（手工构造最小 PDF，不依赖外部样本文件）
# ---------------------------------------------------------------------------

def _make_pdf(page_texts: list[str]) -> bytes:
    page_count = len(page_texts)
    objects: dict[int, bytes] = {}
    objects[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    kids = " ".join(f"{3 + index * 2} 0 R" for index in range(page_count))
    objects[2] = f"<< /Type /Pages /Kids [{kids}] /Count {page_count} >>".encode("ascii")
    font_id = 3 + 2 * page_count
    for index, text in enumerate(page_texts):
        page_id = 3 + index * 2
        content_id = page_id + 1
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content_id} 0 R "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> >>"
        ).encode("ascii")
        stream = f"BT /F1 18 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
        objects[content_id] = (
            b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream"
        )
    objects[font_id] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}
    for number in range(1, font_id + 1):
        offsets[number] = len(output)
        output += f"{number} 0 obj\n".encode("ascii") + objects[number] + b"\nendobj\n"
    xref_position = len(output)
    output += f"xref\n0 {font_id + 1}\n".encode("ascii") + b"0000000000 65535 f \n"
    for number in range(1, font_id + 1):
        output += f"{offsets[number]:010d} 00000 n \n".encode("ascii")
    output += (
        f"trailer\n<< /Size {font_id + 1} /Root 1 0 R >>\nstartxref\n{xref_position}\n%%EOF\n".encode("ascii")
    )
    return bytes(output)


def test_extract_pdf_text_multipage():
    data = _make_pdf(["First WhimNote page", "Second WhimNote page"])
    result = importers.extract_document("sample.pdf", "application/pdf", data)
    assert result["parse_status"] == "parsed"
    assert result["parse_error"] == ""
    assert "First WhimNote page" in result["text_content"]
    assert "Second WhimNote page" in result["text_content"]
    assert "First WhimNote page\n\nSecond WhimNote page" in result["text_content"]

    by_ext = importers.extract_document("other.pdf", "application/octet-stream", data)
    assert by_ext["parse_status"] == "parsed"


def test_extract_pdf_damaged_and_encrypted():
    damaged = importers.extract_document("bad.pdf", "application/pdf", b"%PDF-1.4 broken content")
    assert damaged["parse_status"] == "failed"
    assert damaged["text_content"] == ""
    assert "PDF" in damaged["parse_error"]

    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(io.BytesIO(_make_pdf(["Secret WhimNote text"])))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.encrypt("secret-password")
    buffer = io.BytesIO()
    writer.write(buffer)
    encrypted = importers.extract_document("locked.pdf", "application/pdf", buffer.getvalue())
    assert encrypted["parse_status"] == "failed"
    assert "加密" in encrypted["parse_error"]


def test_extract_pdf_scanned_skipped_and_page_limit(monkeypatch):
    empty = importers.extract_document("scan.pdf", "application/pdf", _make_pdf([""]))
    assert empty["parse_status"] == "skipped"
    assert "未提取到文本" in empty["parse_error"]
    assert "OCR" in empty["parse_error"]

    monkeypatch.setattr(importers, "PDF_MAX_PAGES", 1)
    data = _make_pdf(["Page one content", "Page two content"])
    limited = importers.extract_document("many.pdf", "application/pdf", data)
    assert limited["parse_status"] == "parsed"
    assert "Page one content" in limited["text_content"]
    assert "Page two content" not in limited["text_content"]
    assert "仅提取前 1 页" in limited["text_content"]
    assert "共 2 页" in limited["text_content"]


def test_extract_pdf_truncation():
    data = _make_pdf(["A" * 100])
    result = importers.extract_document("long.pdf", "application/pdf", data, max_chars=30)
    assert result["parse_status"] == "parsed"
    assert len(result["text_content"]) <= 30
    assert "已截断" in result["text_content"]

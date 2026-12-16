#!/usr/bin/env python3
"""WhimNote agent skill CLI: record -> summarize -> export -> verify."""

from __future__ import annotations

import argparse
import html as html_lib
import json
import mimetypes
import os
import re
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib import error as urlerror
from urllib import request as urlrequest

VERSION = "0.2.0"
DEFAULT_BASE_URL = "http://127.0.0.1:8000"
DEFAULT_TIMEOUT = 240
AI_HTTP_TIMEOUT = 420
POLL_SECONDS = 1.0
MAX_RECORDS = 120
MAX_CHUNK_CHARS = 4000
DEFAULT_MIN_RECORDS = 3
USER_AGENT = f"whimnote-minutes-skill/{VERSION}"


class SkillError(Exception):
    kind = "error"
    exit_code = 1

    def __init__(self, message: str, *, hint: str | None = None, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.details = details or {}


class UsageError(SkillError):
    kind = "usage"
    exit_code = 2


class DecisionRequired(SkillError):
    kind = "decision_required"
    exit_code = 2


class ServiceError(SkillError):
    kind = "service"
    exit_code = 3


class VerificationError(SkillError):
    kind = "verification_failed"
    exit_code = 4


def emit(payload: dict[str, Any]) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def use_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# Settings / paths
# --------------------------------------------------------------------------- #


@dataclass
class Settings:
    root: Path | None
    env_file: Path | None
    base_url: str
    token: str
    token_source: str


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return values
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _is_whimnote_root(base: Path) -> bool:
    try:
        return (base / "backend" / "app" / "main.py").is_file()
    except OSError:
        return False


def detect_root(explicit: str | None) -> Path | None:
    seen: set[str] = set()

    def check(raw: str | Path) -> Path | None:
        try:
            base = Path(raw).expanduser().resolve()
        except OSError:
            return None
        key = str(base)
        if key in seen:
            return None
        seen.add(key)
        return base if _is_whimnote_root(base) else None

    if explicit:
        found = check(explicit)
        if found is None:
            raise UsageError(f"--root 不是有效的 WhimNote 仓库：{explicit}（需包含 backend/app/main.py）")
        return found
    env_root = os.getenv("WHIMNOTE_ROOT")
    if env_root:
        found = check(env_root)
        if found is not None:
            return found
    try:
        script_path = Path(__file__).resolve()
        for candidate in [script_path.parent, *script_path.parents]:
            found = check(candidate)
            if found is not None:
                return found
    except OSError:
        pass
    try:
        cwd = Path.cwd().resolve()
        for candidate in [cwd, *cwd.parents]:
            found = check(candidate)
            if found is not None:
                return found
    except OSError:
        pass
    return None


def load_settings(args: argparse.Namespace, fallback_base_url: str | None = None) -> Settings:
    root = detect_root(getattr(args, "root", None))
    explicit_env = getattr(args, "env_file", None)
    env_file: Path | None = None
    if explicit_env:
        env_file = Path(explicit_env).expanduser()
        if not env_file.is_file():
            raise UsageError(f"--env-file 不存在：{env_file}")
        env_file = env_file.resolve()
    elif root is not None and (root / ".env").is_file():
        env_file = (root / ".env").resolve()
    env_values = _parse_env_file(env_file) if env_file else {}

    token = (os.getenv("WHIMNOTE_TOKEN") or "").strip()
    token_source = "env:WHIMNOTE_TOKEN"
    if not token:
        token = (env_values.get("APP_ACCESS_TOKEN") or "").strip()
        token_source = f"env_file:{env_file.name}" if env_file else "missing"
    if not token:
        raise UsageError(
            "未找到 WhimNote 访问口令。",
            hint="请确保 WhimNote 仓库 .env 中有 APP_ACCESS_TOKEN，或设置环境变量 WHIMNOTE_TOKEN / 用 --root、--env-file 指向正确的配置。",
        )

    base_url = (getattr(args, "base_url", None) or os.getenv("WHIMNOTE_URL") or env_values.get("WHIMNOTE_URL") or "").strip()
    if not base_url and fallback_base_url:
        base_url = fallback_base_url.strip()
    if not base_url and env_values:
        host = env_values.get("APP_HOST") or "127.0.0.1"
        port = env_values.get("APP_PORT") or "8000"
        base_url = f"http://{host}:{port}"
    base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
    return Settings(root=root, env_file=env_file, base_url=base_url, token=token, token_source=token_source)


def start_hint(settings: Settings) -> str:
    if settings.root is not None:
        return (
            f'WhimNote 后端似乎未启动。可在仓库 {settings.root} 中运行：'
            f'cd "{settings.root}"; .\\.venv\\Scripts\\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000'
            "（或询问用户后启动）。"
        )
    return "WhimNote 后端似乎未启动；请先启动本机 WhimNote 服务（默认 http://127.0.0.1:8000），或用 --base-url 指定地址。"


# --------------------------------------------------------------------------- #
# HTTP client
# --------------------------------------------------------------------------- #


class ApiClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.origin = settings.base_url.rstrip("/")
        self.api = self.origin + "/api"

    def _url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        if path.startswith("/api/"):
            return self.origin + path
        return self.api + (path if path.startswith("/") else "/" + path)

    def _headers(self, auth: bool, content_type: str | None = None) -> dict[str, str]:
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if auth:
            headers["Authorization"] = f"Bearer {self.settings.token}"
        if content_type:
            headers["Content-Type"] = content_type
        return headers

    def _handle_http_error(self, exc: urlerror.HTTPError, method: str, path: str) -> None:
        raw = b""
        try:
            raw = exc.read()
        except Exception:
            pass
        body_text = raw.decode("utf-8", errors="replace")
        detail = body_text.strip()
        try:
            parsed = json.loads(body_text) if body_text else {}
            if isinstance(parsed, dict) and parsed.get("detail") is not None:
                detail = str(parsed.get("detail"))
        except json.JSONDecodeError:
            pass
        detail = detail[:1200]
        hint = None
        if exc.code == 401:
            hint = "访问口令无效。请检查 WHIMNOTE_TOKEN 或 WhimNote 仓库 .env 中的 APP_ACCESS_TOKEN。"
        elif exc.code == 409:
            hint = "可能是已有进行中的纪要或纪要已归档；先运行 sessions / status 查看，再决定追加、归档新建或导出。"
        elif exc.code == 502:
            hint = "AI 排版或模型调用失败；可重试，或改用 --engine standard / 加 --fallback-standard。"
        raise ServiceError(
            f"WhimNote API {method} {path} 失败（HTTP {exc.code}）：{detail}",
            hint=hint,
            details={"status": exc.code, "endpoint": path, "detail": detail},
        ) from exc

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None, *, timeout: float = 60, auth: bool = True) -> Any:
        url = self._url(path)
        data = None
        content_type = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            content_type = "application/json; charset=utf-8"
        req = urlrequest.Request(url, data=data, method=method.upper(), headers=self._headers(auth, content_type))
        try:
            with urlrequest.urlopen(req, timeout=timeout) as response:
                body = response.read()
        except urlerror.HTTPError as exc:
            self._handle_http_error(exc, method.upper(), path)
        except (urlerror.URLError, TimeoutError, OSError) as exc:
            raise ServiceError(
                f"无法连接 WhimNote 服务（{self.origin}）：{exc}",
                hint=start_hint(self.settings),
                details={"base_url": self.origin},
            ) from exc
        if not body:
            return {}
        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ServiceError(f"WhimNote 返回了非 JSON 响应（{method} {path}）：{body[:200]!r}") from exc

    def get(self, path: str, *, timeout: float = 60) -> Any:
        return self.request("GET", path, timeout=timeout)

    def post(self, path: str, payload: dict[str, Any] | None = None, *, timeout: float = 60) -> Any:
        return self.request("POST", path, payload or {}, timeout=timeout)

    def patch(self, path: str, payload: dict[str, Any] | None = None, *, timeout: float = 60) -> Any:
        return self.request("PATCH", path, payload or {}, timeout=timeout)

    def upload(self, path: Path, usage_mode: str, *, timeout: float = 180) -> dict[str, Any]:
        boundary = "----WhimNoteSkill" + uuid.uuid4().hex
        filename = path.name.replace('"', "_").replace("\r", "_").replace("\n", "_") or "upload.bin"
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise UsageError(f"无法读取附件：{path}（{exc}）") from exc
        chunks: list[bytes] = []
        chunks.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"usage_mode\"\r\n\r\n{usage_mode}\r\n".encode("utf-8"))
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\nContent-Type: {mime}\r\n\r\n".encode("utf-8")
        )
        chunks.append(data)
        chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(chunks)
        req = urlrequest.Request(
            self._url("/uploads"),
            data=body,
            method="POST",
            headers=self._headers(True, f"multipart/form-data; boundary={boundary}"),
        )
        try:
            with urlrequest.urlopen(req, timeout=timeout) as response:
                raw = response.read()
        except urlerror.HTTPError as exc:
            self._handle_http_error(exc, "POST", "/uploads")
        except (urlerror.URLError, TimeoutError, OSError) as exc:
            raise ServiceError(f"上传附件失败：{exc}", hint=start_hint(self.settings)) from exc
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ServiceError(f"上传附件返回非 JSON：{raw[:200]!r}") from exc

    def download(self, download_url: str, target: Path, *, timeout: float = 120) -> int:
        url = self._url(download_url)
        req = urlrequest.Request(url, method="GET", headers=self._headers(True))
        try:
            with urlrequest.urlopen(req, timeout=timeout) as response:
                data = response.read()
        except urlerror.HTTPError as exc:
            self._handle_http_error(exc, "GET", download_url)
        except (urlerror.URLError, TimeoutError, OSError) as exc:
            raise ServiceError(f"下载导出文件失败：{exc}", hint=start_hint(self.settings)) from exc
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + f".part-{uuid.uuid4().hex[:6]}")
        try:
            temp.write_bytes(data)
            os.replace(temp, target)
        finally:
            if temp.exists():
                try:
                    temp.unlink()
                except OSError:
                    pass
        return len(data)


# --------------------------------------------------------------------------- #
# Text splitting / batch input
# --------------------------------------------------------------------------- #


def _split_long(text: str, limit: int = MAX_CHUNK_CHARS) -> list[str]:
    text = text.strip()
    if len(text) <= limit:
        return [text] if text else []
    units = re.split(r"(?<=[。！？!?；;\n])", text)
    chunks: list[str] = []
    current = ""
    for unit in units:
        if not unit:
            continue
        if len(current) + len(unit) <= limit:
            current += unit
            continue
        if current.strip():
            chunks.append(current.strip())
        current = ""
        if len(unit) > limit:
            for offset in range(0, len(unit), limit):
                piece = unit[offset:offset + limit].strip()
                if piece:
                    chunks.append(piece)
        else:
            current = unit
    if current.strip():
        chunks.append(current.strip())
    return chunks


def _merge_records(records: list[str], max_records: int = MAX_RECORDS) -> list[str]:
    records = [item.strip() for item in records if item and item.strip()]
    if len(records) <= max_records:
        return records
    group = (len(records) + max_records - 1) // max_records
    return ["\n\n".join(records[index:index + group]) for index in range(0, len(records), group)]


def _sentence_units(text: str) -> list[str]:
    parts = re.findall(r"[^。！？!?；;]+[。！？!?；;]?", text)
    return [part.strip() for part in parts if part.strip()]


def _split_longest(records: list[str]) -> list[str]:
    index = max(range(len(records)), key=lambda i: len(records[i]))
    text = records[index]
    if len(text) < 8:
        return records
    cut = len(text) // 2
    for delta in range(0, min(len(text) // 4, 120)):
        for candidate in (cut - delta, cut + delta):
            if 2 <= candidate < len(text) - 2 and text[candidate - 1] in "。！？!?；;，, \n":
                cut = candidate
                delta = 10 ** 9
                break
        if delta >= 10 ** 9:
            break
    left, right = text[:cut].strip(), text[cut:].strip()
    if not left or not right:
        return records
    return records[:index] + [left, right] + records[index + 1:]


def split_text_records(text: str, mode: str, min_records: int = DEFAULT_MIN_RECORDS) -> tuple[list[str], str]:
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        raise UsageError("输入内容为空，无法记录。")
    if mode == "none":
        records = [raw]
        strategy = "none"
    elif mode == "paragraphs":
        paragraphs = [part.strip() for part in re.split(r"\n\s*\n+", raw) if part.strip()]
        records = [chunk for part in paragraphs for chunk in _split_long(part)]
        strategy = "paragraphs"
    elif mode == "lines":
        records = [chunk for line in raw.splitlines() if line.strip() for chunk in _split_long(line.strip())]
        strategy = "lines"
    else:  # auto
        paragraphs = [part.strip() for part in re.split(r"\n\s*\n+", raw) if part.strip()]
        records = [chunk for part in paragraphs for chunk in _split_long(part)]
        strategy = "paragraphs"
        if len(records) < min_records:
            lines = [line.strip() for line in raw.splitlines() if line.strip()]
            line_chunks = [chunk for line in lines for chunk in _split_long(line)]
            if len(line_chunks) > len(records):
                records = line_chunks
                strategy = "lines"
        if len(records) < min_records:
            sentences = _sentence_units(raw)
            sentence_chunks = [chunk for unit in sentences for chunk in _split_long(unit)]
            if len(sentence_chunks) > len(records):
                records = sentence_chunks
                strategy = "sentences"
        if len(records) < min_records and len(raw) >= 24:
            while len(records) < min_records:
                next_records = _split_longest(records)
                if len(next_records) == len(records):
                    break
                records = next_records
            strategy = strategy + "+chunk" if len(records) >= min_records else strategy
    records = _merge_records(records)
    if len(records) < min_records:
        raise UsageError(
            f"输入只生成了 {len(records)} 条记录，而 WhimNote 至少需要 {min_records} 条记录才能生成总结。",
            hint="请补充更多记录内容，或把输入拆成至少 3 段/行/句后重试；不要为了凑数编造内容。",
            details={"records_found": len(records), "min_records": min_records, "strategy": strategy},
        )
    return records, strategy


def _compact_session(session: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": session.get("id"),
        "title": session.get("title"),
        "status": session.get("status"),
        "head_seq": session.get("head_seq"),
        "auto_summary_seconds": session.get("auto_summary_seconds"),
        "context": session.get("context"),
    }


def _derive_title(text: str, fallback: str = "未命名纪要") -> str:
    for line in (text or "").splitlines():
        clean = re.sub(r"^[#>*\-\s]+", "", line).strip()
        if clean:
            clean = re.sub(r"\s+", " ", clean)
            return clean[:24] + ("…" if len(clean) > 24 else "")
    return fallback


def _is_image_path(path: Path) -> bool:
    mime, _ = mimetypes.guess_type(path.name)
    return bool(mime and mime.startswith("image/")) or path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".svg"}


def _validate_attachment_file(path: Path, config: dict[str, Any]) -> None:
    if not path.is_file():
        raise UsageError(f"附件不存在或不是文件：{path}")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise UsageError(f"无法读取附件 {path}：{exc}") from exc
    max_mb = int((((config.get("limits") or {}).get("max_upload_mb")) or 50))
    if size > max_mb * 1024 * 1024:
        raise UsageError(f"附件超过 WhimNote 上限 {max_mb}MB：{path}")
    supports_images = bool((config.get("capabilities") or {}).get("supports_images"))
    if _is_image_path(path) and not supports_images:
        raise UsageError(
            "当前 WhimNote 大模型能力为「仅文本」，不能发送图片附件。",
            hint="可请用户在 WhimNote 右上角「设置」中把模型能力改为「文本 + 图片」，或去掉图片改用文字记录。",
        )
    if size == 0:
        raise UsageError(f"附件为空文件：{path}")


def _resolve_attachment_path(raw_path: str, base_dir: Path) -> Path:
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    try:
        return path.resolve()
    except OSError:
        return path


@dataclass
class BatchInput:
    title: str
    context: str | None
    messages: list[dict[str, Any]]
    source: str
    split: str
    input_chars: int
    warnings: list[str]


def _load_structured_input(spec: Any, args: argparse.Namespace, base_dir: Path, config: dict[str, Any], min_records: int, source: str, input_chars: int) -> BatchInput:
    warnings: list[str] = []
    if isinstance(spec, list):
        spec = {"messages": spec}
    if not isinstance(spec, dict):
        raise UsageError("JSON 输入必须是对象（含 messages/records）或消息数组。")
    title_arg = (getattr(args, "title", None) or "").strip()
    context_arg = (getattr(args, "context", None) or "").strip()
    title = title_arg or str(spec.get("title") or "").strip()
    context = context_arg or str(spec.get("context") or "").strip() or None
    raw_messages = spec.get("messages")
    if raw_messages is None:
        raw_messages = spec.get("records")
    if raw_messages is None and isinstance(spec.get("text"), str):
        raw_messages = [{"text": spec["text"]}]
    if not isinstance(raw_messages, list) or not raw_messages:
        raise UsageError("JSON 输入需要非空的 messages（或 records）数组。")
    default_usage = getattr(args, "usage", "auto")
    messages: list[dict[str, Any]] = []
    for index, item in enumerate(raw_messages, 1):
        if isinstance(item, str):
            text, raw_attachments = item, []
        elif isinstance(item, dict):
            text = item.get("text")
            if text is None:
                text = item.get("content", "")
            raw_attachments = item.get("attachments") or item.get("files") or []
            if isinstance(raw_attachments, (str, dict)):
                raw_attachments = [raw_attachments]
        else:
            raise UsageError(f"messages[{index}] 必须是字符串或对象。")
        text = str(text or "").strip()
        attachments: list[dict[str, Any]] = []
        for attachment in raw_attachments:
            if isinstance(attachment, str):
                raw_path, usage = attachment, default_usage
            elif isinstance(attachment, dict):
                raw_path = attachment.get("path") or attachment.get("file") or attachment.get("source")
                usage = attachment.get("usage_mode") or attachment.get("usage") or attachment.get("role") or default_usage
                if not raw_path:
                    raise UsageError(f"messages[{index}] 的附件缺少 path/file 字段。")
            else:
                raise UsageError(f"messages[{index}] 的 attachments 项必须是路径字符串或对象。")
            usage = str(usage).strip().lower()
            if usage not in ("auto", "source", "illustration"):
                raise UsageError(f"不支持的图片用途 {usage!r}（可选 auto / source / illustration）。")
            resolved = _resolve_attachment_path(str(raw_path), base_dir)
            _validate_attachment_file(resolved, config)
            attachments.append({"path": resolved, "usage_mode": usage})
        if not text and not attachments:
            continue
        messages.append({"text": text, "attachments": attachments})
    if not messages:
        raise UsageError("JSON 输入中没有可发送的记录。")
    if len(messages) < min_records:
        raise UsageError(
            f"JSON 输入只包含 {len(messages)} 条消息，而 WhimNote 至少需要 {min_records} 条记录才能生成总结。",
            hint="请提供至少 3 条 messages，或改用纯文本输入让脚本自动分段（不要为了凑数编造内容）。",
            details={"messages": len(messages), "min_records": min_records},
        )
    if not title:
        joined = "\n\n".join(str(msg.get("text") or "") for msg in messages)
        title = _derive_title(joined)
        warnings.append(f"未提供 title，已从内容推导为「{title}」")
    return BatchInput(title=title, context=context, messages=messages, source=source, split="explicit", input_chars=input_chars, warnings=warnings)


def load_batch_input(args: argparse.Namespace, config: dict[str, Any], min_records: int) -> BatchInput:
    raw_input = str(getattr(args, "input", "") or "").strip()
    if not raw_input:
        raise UsageError("缺少 --input（文件路径或 - 表示标准输入）。")
    if raw_input == "-":
        text = sys.stdin.read()
        base_dir = Path.cwd().resolve()
        source = "stdin"
        input_path: Path | None = None
    else:
        input_path = Path(raw_input).expanduser()
        if not input_path.is_absolute():
            input_path = (Path.cwd() / input_path).resolve()
        if not input_path.is_file():
            raise UsageError(f"输入文件不存在：{input_path}")
        try:
            text = input_path.read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise UsageError(f"无法读取输入文件 {input_path}：{exc}") from exc
        base_dir = input_path.parent
        source = f"file:{input_path.name}"
    stripped = text.lstrip()
    parsed_json: Any = None
    looks_json = stripped.startswith("{") or stripped.startswith("[") or (input_path is not None and input_path.suffix.lower() == ".json")
    if looks_json:
        try:
            parsed_json = json.loads(text)
        except json.JSONDecodeError as exc:
            if input_path is not None and input_path.suffix.lower() == ".json":
                raise UsageError(f"JSON 输入解析失败（{input_path}）：{exc}") from exc
            parsed_json = None
    if parsed_json is not None:
        return _load_structured_input(parsed_json, args, base_dir, config, min_records, source, len(text))
    warnings: list[str] = []
    split_mode = getattr(args, "split", "auto") or "auto"
    records, strategy = split_text_records(text, split_mode, min_records=min_records)
    title_arg = (getattr(args, "title", None) or "").strip()
    context = (getattr(args, "context", None) or "").strip() or None
    title = title_arg
    if not title:
        title = _derive_title(text)
        warnings.append(f"未提供 title，已从内容推导为「{title}」")
    attachments: list[dict[str, Any]] = []
    usage = str(getattr(args, "usage", "auto") or "auto").strip().lower()
    if usage not in ("auto", "source", "illustration"):
        raise UsageError(f"不支持的图片用途 {usage!r}（可选 auto / source / illustration）。")
    for raw_attach in (getattr(args, "attach", None) or []):
        path = _resolve_attachment_path(raw_attach, Path.cwd().resolve())
        _validate_attachment_file(path, config)
        attachments.append({"path": path, "usage_mode": usage})
    messages = [{"text": record, "attachments": []} for record in records]
    if attachments:
        messages[0]["attachments"] = attachments
    return BatchInput(title=title, context=context, messages=messages, source=source, split=strategy, input_chars=len(text), warnings=warnings)


# --------------------------------------------------------------------------- #
# Session / message / summary helpers
# --------------------------------------------------------------------------- #


def _resolve_target_session(
    client: ApiClient,
    *,
    session_id: str | None,
    new: bool,
    title: str,
    context: str | None,
    archive_current: bool,
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    warnings: list[str] = []
    if session_id:
        if new:
            raise UsageError("--session-id 与 --new 不能同时使用。")
        session = client.get(f"/sessions/{session_id}").get("session") or {}
        if session.get("status") != "active":
            raise UsageError(
                f"纪要「{session.get('title')}」状态为 {session.get('status')}，不能追加记录。",
                hint="请用 sessions 查看进行中的纪要；归档纪要只能 summarize/export。",
                details={"session": _compact_session(session)},
            )
        return session, {"mode": "appended", "archived_session_id": None}, warnings
    if not new:
        raise UsageError("需要 --session-id（追加到已有纪要）或 --new（新建纪要）。", hint="先用 sessions 查看现有纪要。")
    sessions = client.get("/sessions").get("items") or []
    active = [item for item in sessions if item.get("status") == "active"]
    if active and not archive_current:
        current = active[0]
        raise DecisionRequired(
            f"已有进行中的纪要「{current.get('title')}」（{current.get('id')}，{current.get('head_seq')} 条记录）。为避免静默归档，本次未创建新纪要。",
            hint="请询问用户：追加到现有纪要（--session-id <id>），还是归档它并新建（--archive-current）。得到明确答复后再执行。",
            details={
                "active_sessions": [_compact_session(item) for item in active],
                "options": [
                    {"action": "append", "flag": f"--session-id {current.get('id')}"},
                    {"action": "archive_and_new", "flag": "--archive-current"},
                ],
            },
        )
    payload = {
        "title": title or "未命名纪要",
        "context": context or None,
        "archive_current": bool(active),
    }
    created = client.post("/sessions", payload, timeout=60)
    session = created.get("session") or {}
    archived_id = active[0].get("id") if active else None
    if archived_id:
        warnings.append(f"已按 --archive-current 归档原进行中纪要 {archived_id}")
    return session, {"mode": "created", "archived_session_id": archived_id}, warnings


def _send_message(client: ApiClient, session_id: str, text: str, attachments: list[dict[str, Any]]) -> dict[str, Any]:
    payload: dict[str, Any] = {"text": text or "", "capture_session_id": session_id}
    if attachments:
        payload["attachments"] = [
            {"id": item["id"], "usage_mode": item["usage_mode"]} for item in attachments
        ]
    return client.post("/messages", payload, timeout=120)


def _upload_attachments(client: ApiClient, attachments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    uploaded: list[dict[str, Any]] = []
    for item in attachments:
        result = client.upload(Path(item["path"]), item["usage_mode"])
        attachment = result.get("attachment") or {}
        if not attachment.get("id"):
            raise ServiceError("上传附件后未返回 attachment.id。", details={"file": str(item["path"])})
        uploaded.append({"id": attachment["id"], "usage_mode": item["usage_mode"], "filename": attachment.get("filename")})
    return uploaded


def wait_for_images(client: ApiClient, session_id: str, *, deadline: float) -> list[str]:
    warnings: list[str] = []
    while True:
        items = client.get(f"/messages?session_id={session_id}&limit=500").get("items") or []
        pending = []
        failed = []
        for message in items:
            for attachment in message.get("attachments") or []:
                mime = str(attachment.get("mime") or "")
                if not mime.startswith("image/"):
                    continue
                status = attachment.get("vision_status")
                if status == "pending":
                    pending.append(attachment.get("filename") or attachment.get("id"))
                elif status == "failed":
                    failed.append(attachment.get("filename") or attachment.get("id"))
        if failed and not warnings:
            warnings.append(f"图片视觉分析失败：{', '.join(str(name) for name in failed)}；已继续使用其余内容。")
        if not pending:
            return warnings
        if time.monotonic() >= deadline:
            raise ServiceError(
                f"等待图片分析超时，仍有 {len(pending)} 张图片在分析中。",
                hint=f"记录已保存（session_id={session_id}）；可稍后运行 summarize/export 继续，或加大 --timeout。",
                details={"session_id": session_id, "pending": pending[:10]},
            )
        time.sleep(POLL_SECONDS)


def _summary_view(artifact: dict[str, Any] | None) -> dict[str, Any] | None:
    if not artifact:
        return None
    content = artifact.get("content_json") if isinstance(artifact.get("content_json"), dict) else {}
    return {
        "version": artifact.get("version"),
        "kind": artifact.get("kind"),
        "covered_to_seq": artifact.get("covered_to_seq"),
        "model": artifact.get("model"),
        "created_at": artifact.get("created_at"),
        "overview": content.get("overview") or "",
        "topics": content.get("topics") or [],
        "decisions": content.get("decisions") or [],
        "action_items": content.get("action_items") or [],
        "open_questions": content.get("open_questions") or [],
        "sources": content.get("sources") or [],
    }


def _artifact_covers(artifact: dict[str, Any] | None, head_seq: int) -> bool:
    if not artifact:
        return False
    try:
        return int(artifact.get("covered_to_seq") or 0) >= int(head_seq or 0)
    except (TypeError, ValueError):
        return False


def ensure_summary(
    client: ApiClient,
    session_id: str,
    config: dict[str, Any],
    *,
    deadline: float,
    force_refresh: bool = False,
    wait_images: bool = True,
) -> dict[str, Any]:
    min_records = int(((config.get("summary") or {}).get("min_records")) or DEFAULT_MIN_RECORDS)
    session = client.get(f"/sessions/{session_id}").get("session") or {}
    if not session:
        raise ServiceError(f"纪要不存在：{session_id}")
    status = session.get("status")
    if status != "active":
        body = client.get(f"/sessions/{session_id}/minutes")
        artifact = body.get("artifact")
        if artifact and not force_refresh:
            return {"session": session, "artifact": artifact, "minutes": body, "warnings": []}
        if force_refresh:
            raise UsageError(f"纪要状态为 {status}，不能重新总结；已有总结仍可导出。")
        raise UsageError(
            f"纪要状态为 {status}，且没有可导出的总结。",
            hint="归档纪要不会生成新总结；请改用进行中的纪要，或先记录足够内容并生成总结。",
        )
    warnings: list[str] = []
    if wait_images:
        warnings.extend(wait_for_images(client, session_id, deadline=deadline))
    body = client.get(f"/sessions/{session_id}/minutes")
    head_seq = int(body.get("head_seq") or 0)
    if head_seq < min_records:
        raise UsageError(
            f"当前只有 {head_seq} 条记录，WhimNote 至少需要 {min_records} 条记录才能生成总结。",
            hint="请补充记录后重试；不要编造内容凑数。",
            details={"session_id": session_id, "head_seq": head_seq, "min_records": min_records},
        )
    baseline_id = (body.get("artifact") or {}).get("id") if force_refresh else None
    triggered = 0
    last_trigger = 0.0
    while True:
        body = client.get(f"/sessions/{session_id}/minutes")
        session = client.get(f"/sessions/{session_id}").get("session") or session
        artifact = body.get("artifact")
        head_seq = int(body.get("head_seq") or 0)
        summarizing = bool(body.get("summarizing"))
        fresh = _artifact_covers(artifact, head_seq)
        if fresh and not summarizing:
            if not force_refresh or (artifact or {}).get("id") != baseline_id:
                return {"session": session, "artifact": artifact, "minutes": body, "warnings": warnings}
        now = time.monotonic()
        needs_trigger = not summarizing and (
            not fresh or (force_refresh and artifact is not None and artifact.get("id") == baseline_id)
        )
        if needs_trigger and triggered < 4 and (now - last_trigger >= 4.0):
            response = client.post(f"/sessions/{session_id}/refresh-summary", {}, timeout=60)
            triggered += 1
            last_trigger = now
            if response.get("ignored") and not response.get("summarizing"):
                warnings.append("总结任务未启动（可能被忽略）；继续等待已有任务。")
        if time.monotonic() >= deadline:
            raise ServiceError(
                f"等待总结超时（session_id={session_id}，当前已覆盖 {int((artifact or {}).get('covered_to_seq') or 0)}/{head_seq} 条）。",
                hint="可稍后运行 summarize/export 继续等待或重试；若模型不可用，请检查 WhimNote 的大模型设置与任务状态。",
                details={"session_id": session_id, "head_seq": head_seq, "artifact": _summary_view(artifact), "summarizing": summarizing},
            )
        time.sleep(POLL_SECONDS)


# --------------------------------------------------------------------------- #
# Export / verification / delivery
# --------------------------------------------------------------------------- #


_EXTERNAL_RESOURCE_RE = re.compile(
    r"<(?:script|link|img|iframe|source|video|audio|embed|object)\b[^>]*?\b(?:src|href)\s*=\s*(['\"])(?:(?:https?|file):)?//",
    re.IGNORECASE,
)
_EXTERNAL_URL_ATTR_RE = re.compile(
    r"<(?:script|link|img|iframe|source|video|audio|embed|object)\b[^>]*?\b(?:src|href)\s*=\s*(['\"])(?:https?|file):",
    re.IGNORECASE,
)


def verify_export(html_text: str, preview: dict[str, Any] | None, *, engine_used: str, session: dict[str, Any]) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: Any = None) -> None:
        item: dict[str, Any] = {"name": name, "ok": bool(ok)}
        if not ok and detail is not None:
            item["detail"] = detail
        checks.append(item)

    stripped = html_text.strip()
    add("html_structure", stripped.lower().startswith("<!doctype html>") and stripped.lower().endswith("</html>") and len(html_text) > 1000, {"bytes": len(html_text.encode("utf-8"))})
    title = str(session.get("title") or "").strip()
    if title:
        add("title_present", html_lib.escape(title, quote=True) in html_text, {"title": title})
    tabs = re.findall(r'data-tab="([^"]+)"', html_text)
    add("tabs_present", len(tabs) >= 2 and "raw" in tabs, {"tabs": tabs[:8]})
    add("raw_tab_last", bool(tabs) and tabs[-1] == "raw", {"tabs": tabs[-6:]})
    add("raw_panel_present", 'id="panel-raw"' in html_text and "原始记录" in html_text)
    add("print_ready", "@media print" in html_text and "class=\"print-btn\"" in html_text)
    external_hits = _EXTERNAL_RESOURCE_RE.findall(html_text) or _EXTERNAL_URL_ATTR_RE.findall(html_text)
    add("offline_self_contained", not external_hits and not re.search(r"url\(\s*['\"]?https?://", html_text, re.I), {"external_resource_refs": len(external_hits)})
    if engine_used == "ai":
        add("ai_layout_marker", "AI 编排" in html_text)
    if preview is not None:
        raw_messages = preview.get("raw_messages") or []
        figures = preview.get("figures") or []
        counts = preview.get("counts") or {}
        raw_count = html_text.count('class="raw-item"')
        add("raw_record_count", raw_count == len(raw_messages), {"expected": len(raw_messages), "found": raw_count})
        missing_text: list[str] = []
        missing_files: list[str] = []
        for message in raw_messages:
            text = str(message.get("text") or "").strip()
            seq = message.get("seq")
            if text and html_lib.escape(text, quote=True) not in html_text:
                missing_text.append(str(seq if seq is not None else message.get("id")))
            for attachment in message.get("attachments") or []:
                filename = str(attachment.get("filename") or "").strip()
                if filename and html_lib.escape(filename, quote=True) not in html_text:
                    missing_files.append(f"{seq}:{filename}")
        add("raw_text_preserved", not missing_text, {"missing_seq": missing_text})
        add("raw_attachments_preserved", not missing_files, {"missing": missing_files[:10]})
        figure_count = html_text.count('class="figure"')
        add("figure_count", figure_count == len(figures), {"expected": len(figures), "found": figure_count})
        missing_figures: list[str] = []
        missing_captions: list[str] = []
        for figure in figures:
            number = figure.get("figure_no")
            if f'id="fig-{number}"' not in html_text or f'data-clone="fig-img-{number}"' not in html_text:
                missing_figures.append(str(number))
            caption = str(figure.get("caption") or "").strip()
            if caption and html_lib.escape(caption, quote=True) not in html_text:
                missing_captions.append(str(number))
        add("figures_present", not missing_figures, {"missing_figure_no": missing_figures})
        add("figure_captions_present", not missing_captions, {"missing_figure_no": missing_captions})
        source_images = 0
        for message in raw_messages:
            for attachment in message.get("attachments") or []:
                if str(attachment.get("mime") or "").startswith("image/") and not attachment.get("figure_no"):
                    source_images += 1
        expected_base64 = len(figures) + source_images
        base64_count = len(re.findall(r'<img\b[^>]*?\bsrc="data:image/', html_text))
        add("images_embedded", base64_count >= expected_base64, {"expected_at_least": expected_base64, "found": base64_count, "figures": len(figures), "source_images": source_images})
    return checks


def _unique_target(out_dir: Path, filename: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(filename).name or "minutes.html"
    target = out_dir / safe_name
    if not target.exists():
        return target
    stem, suffix = target.stem, target.suffix
    counter = 2
    while True:
        candidate = out_dir / f"{stem}-{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def export_and_verify(
    client: ApiClient,
    session: dict[str, Any],
    *,
    engine: str,
    fallback_standard: bool,
    out_dir: Path,
    timeout: float,
    verify: bool,
    warnings: list[str],
) -> dict[str, Any]:
    session_id = str(session["id"])
    requested = engine
    used = engine
    fallback = False
    exported: dict[str, Any]
    try:
        response = client.post(
            f"/sessions/{session_id}/export",
            {"format": "html", "engine": engine},
            timeout=AI_HTTP_TIMEOUT if engine == "ai" else max(120.0, timeout),
        )
        exported = response.get("export") or {}
        used = str(exported.get("engine") or engine)
    except ServiceError as exc:
        status = int((exc.details or {}).get("status") or 0)
        if engine == "ai" and fallback_standard and status in (400, 500, 502):
            warnings.append(f"AI 排版失败，已按 --fallback-standard 回退标准排版：{exc.message}")
            response = client.post(
                f"/sessions/{session_id}/export",
                {"format": "html", "engine": "standard"},
                timeout=max(120.0, timeout),
            )
            exported = response.get("export") or {}
            used = "standard"
            fallback = True
        else:
            raise
    filename = str(exported.get("filename") or f"{session_id}.html")
    target = _unique_target(out_dir, filename)
    try:
        byte_count = client.download(str(exported.get("download_url") or ""), target, timeout=max(120.0, timeout))
    except Exception:
        try:
            if target.exists():
                target.unlink()
        except OSError:
            pass
        raise
    html_text = target.read_text(encoding="utf-8", errors="replace")
    preview = client.get(f"/sessions/{session_id}/preview") if verify else None
    checks = verify_export(html_text, preview, engine_used=used, session=session) if verify else []
    verification = {"ok": all(item["ok"] for item in checks), "checks": checks} if verify else {"ok": None, "checks": [], "skipped": True}
    result = {
        "engine_requested": requested,
        "engine_used": used,
        "fallback": fallback,
        "filename": target.name,
        "path": str(target.resolve()),
        "bytes": byte_count,
        "download_url": exported.get("download_url"),
        "verification": verification,
    }
    if verify and not verification["ok"]:
        failed = [item for item in checks if not item["ok"]]
        raise VerificationError(
            f"导出文件校验未通过（{len(failed)} 项失败）：{', '.join(item['name'] for item in failed)}",
            hint="文件已保存，但可能缺少原始记录/配图或未满足离线自包含；请查看 details 并检查导出或服务状态。",
            details={"session_id": session_id, "export": result, "failed_checks": failed},
        )
    return result


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #


def _connect(args: argparse.Namespace, fallback_base_url: str | None = None) -> tuple[Settings, ApiClient, dict[str, Any]]:
    settings = load_settings(args, fallback_base_url=fallback_base_url)
    client = ApiClient(settings)
    config = client.get("/config")
    return settings, client, config


def cmd_doctor(args: argparse.Namespace) -> dict[str, Any]:
    settings = load_settings(args)
    client = ApiClient(settings)
    checks: list[dict[str, Any]] = []
    warnings: list[str] = []
    root_ok = settings.root is not None
    checks.append({"name": "repo_root_detected", "ok": root_ok, "path": str(settings.root) if settings.root else None})
    if not root_ok:
        warnings.append("未定位到 WhimNote 仓库（backend/app/main.py）；如只需调用 API 仍可继续，若需启动后端请设置 WHIMNOTE_ROOT 或 --root。")
    checks.append({"name": "token_configured", "ok": bool(settings.token), "source": settings.token_source})
    try:
        health = client.get("/health", timeout=10)
    except ServiceError as exc:
        raise ServiceError(exc.message, hint=start_hint(settings), details={"root": str(settings.root) if settings.root else None, "base_url": settings.base_url}) from exc
    config = client.get("/config", timeout=10)
    summary_cfg = config.get("summary") or {}
    llm_cfg = config.get("llm") or {}
    result = {
        "ok": True,
        "command": "doctor",
        "skill_version": VERSION,
        "root": str(settings.root) if settings.root else None,
        "env_file": str(settings.env_file) if settings.env_file else None,
        "base_url": settings.base_url,
        "token_source": settings.token_source,
        "token_configured": bool(settings.token),
        "health": health,
        "summary": {
            "min_records": summary_cfg.get("min_records"),
            "default_auto_seconds": summary_cfg.get("default_auto_seconds"),
            "auto_options": summary_cfg.get("auto_options"),
        },
        "llm": {
            "configured": llm_cfg.get("configured"),
            "mock": llm_cfg.get("mock"),
            "model_fast": llm_cfg.get("model_fast"),
            "model_strong": llm_cfg.get("model_strong"),
        },
        "capabilities": config.get("capabilities") or {},
        "limits": config.get("limits") or {},
        "checks": checks,
        "warnings": warnings,
    }
    return result


def cmd_sessions(args: argparse.Namespace) -> dict[str, Any]:
    settings, client, _ = _connect(args)
    items = client.get("/sessions").get("items") or []
    active = next((item for item in items if item.get("status") == "active"), None)
    compact = []
    for item in items:
        compact.append({
            "id": item.get("id"),
            "title": item.get("title"),
            "status": item.get("status"),
            "head_seq": item.get("head_seq"),
            "draft_version": item.get("draft_version"),
            "auto_summary_seconds": item.get("auto_summary_seconds"),
            "context": item.get("context"),
            "started_at": item.get("started_at"),
            "archived_at": item.get("archived_at"),
        })
    return {
        "ok": True,
        "command": "sessions",
        "active_session_id": active.get("id") if active else None,
        "items": compact,
    }


def cmd_status(args: argparse.Namespace) -> dict[str, Any]:
    settings, client, config = _connect(args)
    session_id = getattr(args, "session_id", None)
    if not session_id:
        return cmd_sessions(args)
    session = client.get(f"/sessions/{session_id}").get("session") or {}
    body = client.get(f"/sessions/{session_id}/minutes")
    preview = client.get(f"/sessions/{session_id}/preview")
    artifact = body.get("artifact")
    return {
        "ok": True,
        "command": "status",
        "session": _compact_session(session),
        "head_seq": body.get("head_seq"),
        "summarizing": bool(body.get("summarizing")),
        "summary_job_status": body.get("summary_job_status"),
        "auto_summary_seconds": body.get("auto_summary_seconds"),
        "summary": _summary_view(artifact),
        "versions": body.get("versions") or [],
        "counts": preview.get("counts") or {},
        "llm": config.get("llm") or {},
    }


def cmd_record(args: argparse.Namespace) -> dict[str, Any]:
    text = (getattr(args, "text", None) or "").strip()
    text_file = getattr(args, "text_file", None)
    if text and text_file:
        raise UsageError("--text 与 --text-file 不能同时使用。")
    if text_file:
        if text_file == "-":
            text = sys.stdin.read().strip()
        else:
            path = Path(text_file).expanduser()
            if not path.is_file():
                raise UsageError(f"--text-file 不存在：{path}")
            text = path.read_text(encoding="utf-8-sig").strip()
    attach_paths = getattr(args, "attach", None) or []
    if not text and not attach_paths:
        raise UsageError("需要 --text / --text-file 或 --attach 至少一项内容。")
    if getattr(args, "session_id", None) and getattr(args, "archive_current", False):
        raise UsageError("--session-id 与 --archive-current 不能同时使用。")
    _, client, config = _connect(args)
    usage = str(getattr(args, "usage", "auto") or "auto").strip().lower()
    if usage not in ("auto", "source", "illustration"):
        raise UsageError(f"不支持的图片用途 {usage!r}（可选 auto / source / illustration）。")
    attachments: list[dict[str, Any]] = []
    for raw_attach in attach_paths:
        path = _resolve_attachment_path(raw_attach, Path.cwd().resolve())
        _validate_attachment_file(path, config)
        attachments.append({"path": path, "usage_mode": usage})
    title = (getattr(args, "title", None) or "").strip() or _derive_title(text)
    context = (getattr(args, "context", None) or "").strip() or None
    session, action, warnings = _resolve_target_session(
        client,
        session_id=getattr(args, "session_id", None),
        new=bool(getattr(args, "new", False)),
        title=title,
        context=context,
        archive_current=bool(getattr(args, "archive_current", False)),
    )
    uploaded = _upload_attachments(client, attachments)
    response = _send_message(client, str(session["id"]), text, uploaded)
    message = response.get("message") or {}
    session_after = response.get("session") or session
    return {
        "ok": True,
        "command": "record",
        "session": _compact_session(session_after),
        "session_action": action,
        "message": {"id": message.get("id"), "seq": message.get("seq"), "kind": message.get("kind")},
        "attachments": [{"filename": item.get("filename"), "usage_mode": item.get("usage_mode")} for item in uploaded],
        "warnings": warnings,
    }


# --------------------------------------------------------------------------- #
# Interactive listening mode (start -> record ... -> finish / stop)
# --------------------------------------------------------------------------- #


def _state_path(args: argparse.Namespace | None = None) -> Path:
    explicit = ((getattr(args, "state_file", None) if args is not None else None) or os.getenv("WHIMNOTE_LISTEN_STATE") or "").strip()
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_absolute():
            path = Path.cwd() / path
        return path.resolve()
    dsh_session = (os.getenv("DSH_SESSION_ID") or "").strip()
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", dsh_session)[:80]
    name = f"listening-{safe}.json" if safe else "listening.json"
    return Path.home() / ".dsh" / "whimnote-minutes" / name


def _read_listen_state(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _write_listen_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = int(time.time())
    temp = path.with_name(path.name + f".part-{uuid.uuid4().hex[:6]}")
    try:
        temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, path)
    finally:
        if temp.exists():
            try:
                temp.unlink()
            except OSError:
                pass


def _listening_view(state: dict[str, Any], state_path: Path) -> dict[str, Any]:
    return {
        "active": bool(state.get("active")),
        "session_id": state.get("session_id"),
        "title": state.get("title"),
        "title_auto": bool(state.get("title_auto")),
        "context": state.get("context"),
        "started_at": state.get("started_at"),
        "updated_at": state.get("updated_at"),
        "ended_at": state.get("ended_at"),
        "end_reason": state.get("end_reason"),
        "records": state.get("records"),
        "last_seq": state.get("last_seq"),
        "base_url": state.get("base_url"),
        "state_file": str(state_path),
    }


def _listen_controls(state_path: Path) -> dict[str, str]:
    # 默认不需要显式传 state-file；状态文件由命令自动定位（--state-file / WHIMNOTE_LISTEN_STATE 可覆盖）。
    return {
        "record": "listen record --text-file -  (或 --text '...' / --attach path)",
        "summarize": "listen finish --action summary",
        "export": "listen finish --action export [--engine standard|ai] [--fallback-standard] [--out DIR]",
        "stop": "listen stop",
    }


def _read_text_arg(args: argparse.Namespace) -> str:
    text = (getattr(args, "text", None) or "").strip()
    text_file = getattr(args, "text_file", None)
    if text and text_file:
        raise UsageError("--text 与 --text-file 不能同时使用。")
    if text_file:
        if text_file == "-":
            text = sys.stdin.read().strip()
        else:
            path = Path(text_file).expanduser()
            if not path.is_file():
                raise UsageError(f"--text-file 不存在：{path}")
            text = path.read_text(encoding="utf-8-sig").strip()
    return text


def _attachment_specs(args: argparse.Namespace, config: dict[str, Any], base_dir: Path | None = None) -> list[dict[str, Any]]:
    base = base_dir if base_dir is not None else Path.cwd().resolve()
    usage = str(getattr(args, "usage", "auto") or "auto").strip().lower()
    if usage not in ("auto", "source", "illustration"):
        raise UsageError(f"不支持的图片用途 {usage!r}（可选 auto / source / illustration）。")
    specs: list[dict[str, Any]] = []
    for raw_attach in (getattr(args, "attach", None) or []):
        path = _resolve_attachment_path(raw_attach, base)
        _validate_attachment_file(path, config)
        specs.append({"path": path, "usage_mode": usage})
    return specs


def _listen_send(
    client: ApiClient,
    session: dict[str, Any],
    text: str,
    attachments: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    if len(text) > 200_000:
        raise UsageError("单条消息超过 WhimNote 的 200,000 字符上限；请拆成多条发送。")
    uploaded = _upload_attachments(client, attachments)
    response = _send_message(client, str(session["id"]), text, uploaded)
    message = response.get("message") or {}
    session_after = response.get("session") or session
    recorded = {
        "seq": message.get("seq"),
        "chars": len(text),
        "attachments": [{"filename": item.get("filename"), "usage_mode": item.get("usage_mode")} for item in uploaded],
    }
    return session_after, recorded, uploaded, message


def _maybe_auto_title(client: ApiClient, state: dict[str, Any], session: dict[str, Any], text: str) -> tuple[dict[str, Any], str | None, list[str]]:
    warnings: list[str] = []
    if not state.get("title_auto") or not text.strip():
        return session, None, warnings
    current = str(session.get("title") or "").strip()
    if current not in ("", "未命名纪要"):
        state["title_auto"] = False
        return session, None, warnings
    candidate = _derive_title(text)
    if not candidate or candidate == "未命名纪要" or candidate == current:
        return session, None, warnings
    try:
        patched = client.patch(f"/sessions/{session['id']}", {"title": candidate}, timeout=30)
        patched_session = patched.get("session") or session
        state["title"] = str(patched_session.get("title") or candidate)
        state["title_auto"] = False
        return patched_session, state["title"], warnings
    except SkillError as exc:
        warnings.append(f"自动标题更新失败（不影响记录）：{exc.message}")
        return session, None, warnings


def cmd_listen_start(args: argparse.Namespace) -> dict[str, Any]:
    state_path = _state_path(args)
    state = _read_listen_state(state_path)
    active_state = state if state and state.get("active") else None
    if getattr(args, "session_id", None) and getattr(args, "new", False):
        raise UsageError("--session-id 与 --new 不能同时使用。")
    if getattr(args, "session_id", None) and getattr(args, "archive_current", False):
        raise UsageError("--session-id 与 --archive-current 不能同时使用。")

    # 读状态后再决定默认 base_url（续听时沿用开始时的服务地址）
    resume_hint_id = getattr(args, "session_id", None) or (active_state.get("session_id") if active_state and not getattr(args, "new", False) else None)
    fallback_url = active_state.get("base_url") if active_state and resume_hint_id == active_state.get("session_id") else None
    _, client, config = _connect(args, fallback_base_url=fallback_url)
    settings = client.settings
    min_records = int(((config.get("summary") or {}).get("min_records")) or DEFAULT_MIN_RECORDS)

    text = _read_text_arg(args)
    attachments = _attachment_specs(args, config)
    if not text and not attachments:
        initial_text_for_title = ""
    else:
        initial_text_for_title = text

    warnings: list[str] = []
    session: dict[str, Any] | None = None
    resumed = False
    title_auto = False
    action: dict[str, Any] = {"mode": "created", "archived_session_id": None}

    if getattr(args, "session_id", None):
        session_id = str(args.session_id)
        session = client.get(f"/sessions/{session_id}").get("session") or {}
        if session.get("status") != "active":
            raise UsageError(
                f"纪要「{session.get('title')}」状态为 {session.get('status')}，不能开始监听记录。",
                hint="请选择进行中的纪要，或新建一场（listen start --new）。",
                details={"session": _compact_session(session)},
            )
        resumed = bool(active_state and active_state.get("session_id") == session_id)
        title_auto = bool(resumed and active_state.get("title_auto")) if active_state else False
        action = {"mode": "resumed" if resumed else "appended", "archived_session_id": None}
    elif getattr(args, "new", False):
        title = (getattr(args, "title", None) or "").strip() or (_derive_title(initial_text_for_title) if initial_text_for_title else "") or "未命名纪要"
        title_auto = not bool((getattr(args, "title", None) or "").strip()) and not bool(initial_text_for_title)
        context = (getattr(args, "context", None) or "").strip() or None
        session, action, session_warnings = _resolve_target_session(
            client, session_id=None, new=True, title=title, context=context, archive_current=bool(args.archive_current)
        )
        action["mode"] = "created"
        warnings.extend(session_warnings)
    else:
        if active_state and active_state.get("session_id"):
            try:
                candidate = client.get(f"/sessions/{active_state['session_id']}").get("session") or {}
            except ServiceError as exc:
                if int((exc.details or {}).get("status") or 0) == 404:
                    candidate = {}
                else:
                    raise
            if candidate.get("status") == "active":
                session = candidate
                resumed = True
                title_auto = bool(active_state.get("title_auto"))
                action = {"mode": "resumed", "archived_session_id": None}
            else:
                if candidate:
                    warnings.append("之前的监听会话已不在进行中，旧监听状态已结束。")
                old = dict(active_state)
                old.update({"active": False, "ended_at": int(time.time()), "end_reason": "session_inactive"})
                _write_listen_state(state_path, old)
                active_state = None
        if session is None:
            title = (getattr(args, "title", None) or "").strip() or (_derive_title(initial_text_for_title) if initial_text_for_title else "") or "未命名纪要"
            title_auto = not bool((getattr(args, "title", None) or "").strip()) and not bool(initial_text_for_title)
            context = (getattr(args, "context", None) or "").strip() or None
            session, action, session_warnings = _resolve_target_session(
                client, session_id=None, new=True, title=title, context=context, archive_current=bool(args.archive_current)
            )
            action["mode"] = "created"
            warnings.extend(session_warnings)

    title_now = str(session.get("title") or "未命名纪要")
    if title_now not in ("", "未命名纪要"):
        title_auto = False
    now_ts = int(time.time())
    new_state = dict(active_state) if resumed and active_state else {}
    new_state.update({
        "version": 1,
        "active": True,
        "session_id": str(session["id"]),
        "title": title_now,
        "title_auto": bool(title_auto),
        "context": session.get("context"),
        "base_url": settings.base_url,
        "started_at": new_state.get("started_at") or now_ts,
        "records": int(session.get("head_seq") or 0),
        "last_seq": new_state.get("last_seq") if resumed else None,
        "end_reason": None,
    })
    new_state.pop("ended_at", None)
    _write_listen_state(state_path, new_state)

    initial_record: dict[str, Any] | None = None
    if text or attachments:
        try:
            session, recorded, _uploaded, _message = _listen_send(client, session, text, attachments)
            session, title_updated, title_warnings = _maybe_auto_title(client, new_state, session, text)
            warnings.extend(title_warnings)
            initial_record = recorded
            if title_updated:
                initial_record["title_updated"] = title_updated
            new_state.update({
                "title": str(session.get("title") or new_state["title"]),
                "records": int(session.get("head_seq") or new_state["records"]),
                "last_seq": recorded.get("seq"),
                "base_url": settings.base_url,
            })
            _write_listen_state(state_path, new_state)
        except SkillError as exc:
            exc.details = {**(exc.details or {}), "session_id": session.get("id"), "state_file": str(state_path), "listening_active": True}
            exc.hint = (exc.hint + " " if exc.hint else "") + "监听状态与纪要已创建；可重试 listen record 或检查服务。"
            raise

    return {
        "ok": True,
        "command": "listen start",
        "skill_version": VERSION,
        "listening": _listening_view(new_state, state_path),
        "session": _compact_session(session),
        "session_action": action,
        "resumed": resumed,
        "initial_record": initial_record,
        "controls": _listen_controls(state_path),
        "warnings": warnings,
    }


def cmd_listen_record(args: argparse.Namespace) -> dict[str, Any]:
    state_path = _state_path(args)
    state = _read_listen_state(state_path)
    if not state or not state.get("active") or not state.get("session_id"):
        last = state or {}
        raise UsageError(
            "当前没有进行中的监听记录。",
            hint="若用户要开始记录对话，先运行 listen start；若只是往已有纪要追加，请用 record --session-id <id>。",
            details={"state_file": str(state_path), "last_session_id": last.get("session_id"), "last_title": last.get("title")},
        )
    _, client, config = _connect(args, fallback_base_url=state.get("base_url"))
    session_id = str(state["session_id"])
    session = client.get(f"/sessions/{session_id}").get("session") or {}
    if session.get("status") != "active":
        ended = dict(state)
        ended.update({"active": False, "ended_at": int(time.time()), "end_reason": "session_inactive"})
        _write_listen_state(state_path, ended)
        raise UsageError(
            f"正在监听的纪要「{session.get('title')}」状态为 {session.get('status')}，已结束监听。",
            hint="请告诉用户该纪要已归档/不可追加；如需继续记录，用 listen start --new 或 --archive-current 开启新纪要。",
            details={"session": _compact_session(session), "state_file": str(state_path)},
        )
    text = _read_text_arg(args)
    attachments = _attachment_specs(args, config)
    if not text and not attachments:
        raise UsageError("需要记录内容：--text / --text-file 或 --attach 至少一项。")
    warnings: list[str] = []
    try:
        session, recorded, _uploaded, _message = _listen_send(client, session, text, attachments)
    except SkillError as exc:
        exc.details = {**(exc.details or {}), "session_id": session_id, "listening_active": True, "state_file": str(state_path)}
        raise
    title_updated: str | None = None
    if state.get("title_auto") and text:
        candidate = _derive_title(text)
        if candidate and candidate != "未命名纪要" and candidate != (session.get("title") or ""):
            try:
                patched = client.patch(f"/sessions/{session_id}", {"title": candidate}, timeout=30)
                session = patched.get("session") or session
                state["title"] = str(session.get("title") or candidate)
                state["title_auto"] = False
                title_updated = state["title"]
            except SkillError as exc:
                warnings.append(f"自动标题更新失败（不影响记录）：{exc.message}")
    state.update({
        "active": True,
        "title": str(session.get("title") or state.get("title") or "未命名纪要"),
        "base_url": client.settings.base_url,
        "records": int(session.get("head_seq") or state.get("records") or 0),
        "last_seq": recorded.get("seq"),
    })
    _write_listen_state(state_path, state)
    return {
        "ok": True,
        "command": "listen record",
        "recorded": recorded,
        "listening": _listening_view(state, state_path),
        "session": _compact_session(session),
        "title_updated": title_updated,
        "warnings": warnings,
    }


def cmd_listen_status(args: argparse.Namespace) -> dict[str, Any]:
    state_path = _state_path(args)
    state = _read_listen_state(state_path)
    if not state:
        return {"ok": True, "command": "listen status", "listening": {"active": False, "state_file": str(state_path)}, "state_file": str(state_path)}
    result: dict[str, Any] = {
        "ok": True,
        "command": "listen status",
        "listening": _listening_view(state, state_path),
        "state_file": str(state_path),
    }
    if state.get("active") and state.get("session_id"):
        try:
            _, client, _ = _connect(args, fallback_base_url=state.get("base_url"))
            session_id = str(state["session_id"])
            session = client.get(f"/sessions/{session_id}").get("session") or {}
            body = client.get(f"/sessions/{session_id}/minutes")
            preview = client.get(f"/sessions/{session_id}/preview")
            raw_messages = preview.get("raw_messages") or []
            recent = []
            for message in raw_messages[-3:]:
                text = str(message.get("text") or "").strip()
                recent.append({
                    "seq": message.get("seq"),
                    "text": text[:160] + ("…" if len(text) > 160 else ""),
                    "attachments": [att.get("filename") for att in (message.get("attachments") or [])],
                })
            result.update({
                "service_ok": True,
                "session": _compact_session(session),
                "head_seq": body.get("head_seq"),
                "summarizing": bool(body.get("summarizing")),
                "summary": _summary_view(body.get("artifact")),
                "counts": preview.get("counts") or {},
                "recent_records": recent,
            })
            if session.get("status") != "active":
                result["warnings"] = [f"监听会话状态为 {session.get('status')}，记录/结束时需注意。"]
        except SkillError as exc:
            result.update({"service_ok": False, "service_error": {"type": exc.kind, "message": exc.message, "hint": exc.hint}, "warnings": ["无法连接服务读取实时状态；监听状态文件仍保留。"]})
    return result


def cmd_listen_stop(args: argparse.Namespace) -> dict[str, Any]:
    state_path = _state_path(args)
    state = _read_listen_state(state_path)
    if state and state.get("active"):
        reason = (getattr(args, "reason", None) or "stopped").strip() or "stopped"
        state.update({"active": False, "ended_at": int(time.time()), "end_reason": reason})
        _write_listen_state(state_path, state)
        return {
            "ok": True,
            "command": "listen stop",
            "listening": _listening_view(state, state_path),
            "session_id": state.get("session_id"),
            "message": f"监听已结束（{reason}）；已记录的内容保留在纪要中。之后的消息不会自动记录；继续记录用 listen start --session-id {state.get('session_id')}，总结/导出可用 summarize/export 或 listen finish --session-id {state.get('session_id')}。",
        }
    return {
        "ok": True,
        "command": "listen stop",
        "listening": _listening_view(state, state_path) if state else {"active": False, "state_file": str(state_path)},
        "message": "当前没有进行中的监听。",
    }


def cmd_listen_finish(args: argparse.Namespace) -> dict[str, Any]:
    state_path = _state_path(args)
    state = _read_listen_state(state_path)
    active_state = state if state and state.get("active") else None
    requested_session = getattr(args, "session_id", None)
    if active_state:
        session_id = str(active_state.get("session_id") or "")
        if not session_id:
            raise UsageError("监听状态文件缺少 session_id；请用 listen stop 结束旧监听后重新开始。", details={"state_file": str(state_path)})
        if requested_session and requested_session != session_id:
            raise UsageError(
                "当前正在监听另一场纪要，不能对别的纪要执行 listen finish。",
                hint="如只想导出其他纪要，请用 export --session-id <id>；或先 listen stop 结束当前监听。",
                details={"listening_session_id": session_id, "requested_session_id": requested_session},
            )
        fallback_url = active_state.get("base_url")
    else:
        session_id = str(requested_session or "")
        if not session_id:
            raise UsageError(
                "当前没有进行中的监听记录，也未提供 --session-id。",
                hint="若用户要开始记录对话，先运行 listen start；若只是总结/导出已有纪要，请用 summarize/export --session-id <id>，或 listen finish --session-id <id>。",
                details={"state_file": str(state_path), "last_session_id": (state or {}).get("session_id")},
            )
        fallback_url = (state or {}).get("base_url") if (state or {}).get("session_id") == session_id else None
    _, client, config = _connect(args, fallback_base_url=fallback_url)
    action = getattr(args, "action", "export") or "export"
    deadline = time.monotonic() + float(args.timeout)
    warnings: list[str] = []
    try:
        summary_state = ensure_summary(
            client, session_id, config, deadline=deadline, force_refresh=bool(getattr(args, "refresh", False))
        )
        summary_session = summary_state["session"]
        artifact = summary_state["artifact"]
        warnings.extend(summary_state.get("warnings") or [])
        export_result: dict[str, Any] | None = None
        if action == "export":
            out_dir = Path(args.out).expanduser() if getattr(args, "out", None) else (Path.cwd() / "whimnote-exports")
            if not out_dir.is_absolute():
                out_dir = (Path.cwd() / out_dir).resolve()
            export_result = export_and_verify(
                client,
                summary_session,
                engine=getattr(args, "engine", "standard") or "standard",
                fallback_standard=bool(getattr(args, "fallback_standard", False)),
                out_dir=out_dir,
                timeout=float(args.timeout),
                verify=not bool(getattr(args, "no_verify", False)),
                warnings=warnings,
            )
    except SkillError as exc:
        exc.details = {
            **(exc.details or {}),
            "session_id": session_id,
            "listening_active": bool(active_state),
            "state_file": str(state_path),
        }
        if active_state:
            exc.hint = (exc.hint + " " if exc.hint else "") + "监听状态仍保留；可重试 listen finish，或用 listen stop 结束监听。"
        raise
    finished_state = dict(state) if (state and state.get("session_id") == session_id) else {}
    finished_state.update({
        "version": 1,
        "active": False,
        "session_id": session_id,
        "title": str(summary_session.get("title") or finished_state.get("title") or "未命名纪要"),
        "title_auto": False,
        "context": summary_session.get("context"),
        "base_url": client.settings.base_url,
        "records": int(summary_session.get("head_seq") or 0),
        "ended_at": int(time.time()),
        "end_reason": f"finished_{action}",
        "summary_version": artifact.get("version"),
    })
    if export_result:
        finished_state["export_path"] = export_result.get("path")
    if active_state or (state and state.get("session_id") == session_id):
        _write_listen_state(state_path, finished_state)
    return {
        "ok": True,
        "command": "listen finish",
        "action": action,
        "listening": _listening_view(finished_state, state_path),
        "session": _compact_session(summary_session),
        "summary": _summary_view(artifact),
        "export": export_result,
        "warnings": warnings,
    }


def cmd_run(args: argparse.Namespace) -> dict[str, Any]:
    settings, client, config = _connect(args)
    min_records = int(((config.get("summary") or {}).get("min_records")) or DEFAULT_MIN_RECORDS)
    if getattr(args, "session_id", None) and getattr(args, "archive_current", False):
        raise UsageError("--session-id 与 --archive-current 不能同时使用（前者追加，后者归档新建）。")
    batch = load_batch_input(args, config, min_records=min_records)
    warnings = list(batch.warnings)
    session, action, session_warnings = _resolve_target_session(
        client,
        session_id=getattr(args, "session_id", None),
        new=not bool(getattr(args, "session_id", None)),
        title=batch.title,
        context=batch.context,
        archive_current=bool(getattr(args, "archive_current", False)),
    )
    warnings.extend(session_warnings)
    session_id = str(session["id"])
    sent = 0
    uploaded_total = 0
    message_ids: list[str] = []
    try:
        for item in batch.messages:
            uploaded = _upload_attachments(client, item.get("attachments") or [])
            uploaded_total += len(uploaded)
            response = _send_message(client, session_id, item.get("text") or "", uploaded)
            message = response.get("message") or {}
            if message.get("id"):
                message_ids.append(str(message["id"]))
            session = response.get("session") or session
            sent += 1
    except SkillError as exc:
        exc.details = {**(exc.details or {}), "session_id": session_id, "sent_records": sent, "total_records": len(batch.messages)}
        exc.hint = (exc.hint + " " if exc.hint else "") + f"记录已保存到 session_id={session_id}，可用 status / summarize / export 继续。"
        raise
    deadline = time.monotonic() + float(args.timeout)
    try:
        image_warnings = wait_for_images(client, session_id, deadline=deadline)
        warnings.extend(image_warnings)
        summary_state = ensure_summary(client, session_id, config, deadline=deadline, force_refresh=False, wait_images=False)
    except SkillError as exc:
        exc.details = {**(exc.details or {}), "session_id": session_id, "sent_records": sent, "total_records": len(batch.messages)}
        exc.hint = (exc.hint + " " if exc.hint else "") + f"全部记录已保存到 session_id={session_id}；可稍后运行 summarize / export 继续。"
        raise
    summary_session = summary_state["session"]
    artifact = summary_state["artifact"]
    warnings.extend(summary_state.get("warnings") or [])
    out_dir = Path(args.out).expanduser() if args.out else (Path.cwd() / "whimnote-exports")
    if not out_dir.is_absolute():
        out_dir = (Path.cwd() / out_dir).resolve()
    export_result = export_and_verify(
        client,
        summary_session,
        engine=args.engine,
        fallback_standard=bool(args.fallback_standard),
        out_dir=out_dir,
        timeout=float(args.timeout),
        verify=not bool(args.no_verify),
        warnings=warnings,
    )
    result: dict[str, Any] = {
        "ok": True,
        "command": "run",
        "skill_version": VERSION,
        "session": _compact_session(summary_session),
        "session_action": action,
        "records": {
            "input_source": batch.source,
            "split": batch.split,
            "sent": sent,
            "attachments": uploaded_total,
            "input_chars": batch.input_chars,
            "total_head_seq": summary_session.get("head_seq"),
            "message_ids": message_ids[:5],
        },
        "summary": _summary_view(artifact),
        "export": export_result,
        "warnings": warnings,
    }
    return result


def cmd_summarize(args: argparse.Namespace) -> dict[str, Any]:
    _, client, config = _connect(args)
    session_id = args.session_id
    deadline = time.monotonic() + float(args.timeout)
    state = ensure_summary(client, session_id, config, deadline=deadline, force_refresh=bool(args.refresh))
    return {
        "ok": True,
        "command": "summarize",
        "session": _compact_session(state["session"]),
        "summary": _summary_view(state["artifact"]),
        "refreshed": bool(args.refresh),
        "warnings": state.get("warnings") or [],
    }


def cmd_export(args: argparse.Namespace) -> dict[str, Any]:
    _, client, config = _connect(args)
    session_id = args.session_id
    deadline = time.monotonic() + float(args.timeout)
    state = ensure_summary(client, session_id, config, deadline=deadline, force_refresh=False)
    warnings = list(state.get("warnings") or [])
    out_dir = Path(args.out).expanduser() if args.out else (Path.cwd() / "whimnote-exports")
    if not out_dir.is_absolute():
        out_dir = (Path.cwd() / out_dir).resolve()
    export_result = export_and_verify(
        client,
        state["session"],
        engine=args.engine,
        fallback_standard=bool(args.fallback_standard),
        out_dir=out_dir,
        timeout=float(args.timeout),
        verify=not bool(args.no_verify),
        warnings=warnings,
    )
    return {
        "ok": True,
        "command": "export",
        "session": _compact_session(state["session"]),
        "summary": _summary_view(state["artifact"]),
        "export": export_result,
        "warnings": warnings,
    }


def cmd_verify(args: argparse.Namespace) -> dict[str, Any]:
    file_path = Path(args.file).expanduser()
    if not file_path.is_absolute():
        file_path = (Path.cwd() / file_path).resolve()
    if not file_path.is_file():
        raise UsageError(f"要校验的文件不存在：{file_path}")
    html_text = file_path.read_text(encoding="utf-8", errors="replace")
    preview: dict[str, Any] | None = None
    session: dict[str, Any] = {}
    engine_used = "ai" if args.engine == "ai" else "standard"
    warnings: list[str] = []
    if args.session_id:
        _, client, _ = _connect(args)
        session = client.get(f"/sessions/{args.session_id}").get("session") or {}
        preview = client.get(f"/sessions/{args.session_id}/preview")
    else:
        warnings.append("未提供 --session-id，只做了结构与离线自包含校验，未逐条核对原始记录/配图。")
    checks = verify_export(html_text, preview, engine_used=engine_used, session=session)
    ok = all(item["ok"] for item in checks)
    result = {
        "ok": True,
        "command": "verify",
        "file": str(file_path),
        "verification": {"ok": ok, "checks": checks},
        "warnings": warnings,
    }
    if not ok:
        failed = [item for item in checks if not item["ok"]]
        raise VerificationError(
            f"校验未通过（{len(failed)} 项）：{', '.join(item['name'] for item in failed)}",
            hint="检查导出是否完整、是否包含全部原始记录与配图；如文件陈旧请重新 export。",
            details={"file": str(file_path), "failed_checks": failed},
        )
    return result


# --------------------------------------------------------------------------- #
# Argument parsing
# --------------------------------------------------------------------------- #


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise UsageError(f"参数错误：{message}", hint="运行 `python whimnote.py <命令> --help` 查看用法。")


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", help="WhimNote 仓库路径（默认自动探测）")
    common.add_argument("--env-file", help="指定 .env 文件（默认使用仓库 .env）")
    common.add_argument("--base-url", help=f"WhimNote 服务地址（默认 {DEFAULT_BASE_URL}）")
    common.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help=f"等待图片分析/总结/导出的超时秒数（默认 {DEFAULT_TIMEOUT}）")

    parser = _JsonArgumentParser(
        prog="whimnote.py",
        description="WhimNote agent skill CLI: interactive listen mode, plus batch record -> summarize -> export -> verify.",
    )
    parser.add_argument("--version", action="version", version=f"whimnote-minutes-skill {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("doctor", parents=[common], help="检查服务、口令、仓库与模型配置")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("sessions", parents=[common], help="列出最近的纪要及进行中的纪要")
    p.set_defaults(func=cmd_sessions)

    p = sub.add_parser("status", parents=[common], help="查看某场纪要、总结与配图/原始记录数量")
    p.add_argument("--session-id", default=None, help="纪要 ID（省略时等价于 sessions）")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("run", parents=[common], help="一次完成：导入记录 -> 等待总结 -> 导出 HTML -> 校验")
    p.add_argument("--input", required=True, help="纯文本/Markdown 文件、结构化 JSON 文件，或 - 表示 stdin")
    p.add_argument("--title", default=None, help="纪要标题（新建时使用；缺省从内容推导）")
    p.add_argument("--context", default=None, help="背景/主题（新建时使用，引导总结）")
    p.add_argument("--session-id", default=None, help="追加到已有进行中纪要，而不是新建")
    p.add_argument("--archive-current", action="store_true", help="新建前归档当前进行中的纪要（会改变现有纪要状态）")
    p.add_argument("--engine", choices=["standard", "ai"], default="standard", help="导出排版：standard 稳定快速；ai 由大模型编排标签页与版式")
    p.add_argument("--fallback-standard", action="store_true", help="AI 排版失败时自动回退标准排版")
    p.add_argument("--out", default=None, help="导出文件输出目录（默认 ./whimnote-exports）")
    p.add_argument("--split", choices=["auto", "paragraphs", "lines", "none"], default="auto", help="纯文本切分记录的方式（默认 auto，保证尽量达到 3 条门槛）")
    p.add_argument("--attach", action="append", default=[], help="附加到首条记录的图片/文件路径，可重复")
    p.add_argument("--usage", choices=["auto", "source", "illustration"], default="auto", help="图片用途（默认 auto；仅图片生效）")
    p.add_argument("--no-verify", action="store_true", help="跳过导出后的校验（不建议）")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("record", parents=[common], help="向纪要追加一条记录（文字与/或附件）")
    p.add_argument("--session-id", default=None, help="已有进行中纪要 ID")
    p.add_argument("--new", action="store_true", help="新建纪要")
    p.add_argument("--title", default=None, help="新建时的标题（缺省从内容推导或使用未命名纪要）")
    p.add_argument("--context", default=None, help="新建时的背景/主题")
    p.add_argument("--archive-current", action="store_true", help="新建前归档当前进行中的纪要")
    p.add_argument("--text", default=None, help="要记录的文字")
    p.add_argument("--text-file", default=None, help="从文件读取记录文字（- 表示 stdin）")
    p.add_argument("--attach", action="append", default=[], help="附加到本条记录的图片/文件路径，可重复")
    p.add_argument("--usage", choices=["auto", "source", "illustration"], default="auto", help="图片用途（默认 auto）")
    p.set_defaults(func=cmd_record)

    p = sub.add_parser("summarize", parents=[common], help="等待/确保当前记录已有最新总结")
    p.add_argument("--session-id", required=True, help="纪要 ID")
    p.add_argument("--refresh", action="store_true", help="强制从头重新总结（生成新版本）")
    p.set_defaults(func=cmd_summarize)

    p = sub.add_parser("export", parents=[common], help="确保总结最新并导出 HTML（standard 或 ai），然后校验")
    p.add_argument("--session-id", required=True, help="纪要 ID")
    p.add_argument("--engine", choices=["standard", "ai"], default="standard", help="导出排版引擎")
    p.add_argument("--fallback-standard", action="store_true", help="AI 排版失败时自动回退标准排版")
    p.add_argument("--out", default=None, help="导出文件输出目录（默认 ./whimnote-exports）")
    p.add_argument("--no-verify", action="store_true", help="跳过导出后的校验（不建议）")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("verify", parents=[common], help="校验一份导出的 HTML（原始记录、配图、离线自包含等）")
    p.add_argument("--file", required=True, help="要校验的 HTML 文件")
    p.add_argument("--session-id", default=None, help="对应纪要 ID（强烈建议提供以逐条核对原始输入与配图）")
    p.add_argument("--engine", choices=["standard", "ai"], default="standard", help="该文件使用的排版引擎（ai 时额外检查 AI 标记）")
    p.set_defaults(func=cmd_verify)
    listen_state = argparse.ArgumentParser(add_help=False)
    listen_state.add_argument("--state-file", default=None, help="监听状态文件路径（默认 ~/.dsh/whimnote-minutes/listening-<DSH_SESSION_ID>.json；也可用 WHIMNOTE_LISTEN_STATE）")

    lp = sub.add_parser("listen", help="对话监听模式：开始接收消息并逐条记录，直到用户要求总结/导出/停止")
    lsub = lp.add_subparsers(dest="listen_command", required=True)

    p = lsub.add_parser("start", parents=[common, listen_state], help="开始监听（新建/恢复/追加到已有纪要）；可带首条记录")
    p.add_argument("--session-id", default=None, help="监听已有进行中纪要（继续记录）")
    p.add_argument("--new", action="store_true", help="强制新建一场监听纪要（已有 active 时需 --archive-current）")
    p.add_argument("--title", default=None, help="新建时的标题；缺省时若有首条文字则自动推导，否则先记为未命名并稍后自动命名")
    p.add_argument("--context", default=None, help="新建时的背景/主题")
    p.add_argument("--archive-current", action="store_true", help="新建前归档当前进行中的纪要（必须经用户明确同意）")
    p.add_argument("--text", default=None, help="首条记录文字（若用户的第一句话同时包含内容）")
    p.add_argument("--text-file", default=None, help="从文件读取首条记录文字（- 表示 stdin）")
    p.add_argument("--attach", action="append", default=[], help="首条记录附带的图片/文件路径，可重复")
    p.add_argument("--usage", choices=["auto", "source", "illustration"], default="auto", help="图片用途（默认 auto）")
    p.set_defaults(func=cmd_listen_start)

    p = lsub.add_parser("record", parents=[common, listen_state], help="把用户接下来的一条消息原样记录到当前监听纪要")
    p.add_argument("--text", default=None, help="记录文字（短消息可直接传；多行/特殊字符建议 --text-file -）")
    p.add_argument("--text-file", default=None, help="从文件读取记录文字（- 表示 stdin）")
    p.add_argument("--attach", action="append", default=[], help="附带的图片/文件路径，可重复")
    p.add_argument("--usage", choices=["auto", "source", "illustration"], default="auto", help="图片用途（默认 auto）")
    p.set_defaults(func=cmd_listen_record)

    p = lsub.add_parser("status", parents=[common, listen_state], help="查看监听状态、已记录数量与最近记录（用于恢复/排查）")
    p.set_defaults(func=cmd_listen_status)

    p = lsub.add_parser("finish", parents=[common, listen_state], help="用户要求总结/导出时调用：等待总结（和导出校验）并结束监听")
    p.add_argument("--action", choices=["summary", "export"], default="export", help="summary=只总结；export=总结并导出 HTML（默认）")
    p.add_argument("--refresh", action="store_true", help="从头重新总结（生成新版本）")
    p.add_argument("--engine", choices=["standard", "ai"], default="standard", help="导出排版引擎（action=export 时生效）")
    p.add_argument("--fallback-standard", action="store_true", help="AI 排版失败时自动回退标准排版")
    p.add_argument("--out", default=None, help="导出文件输出目录（默认 ./whimnote-exports）")
    p.add_argument("--no-verify", action="store_true", help="跳过导出后的校验（不建议）")
    p.add_argument("--session-id", default=None, help="无活跃监听时，可指定已有纪要执行总结/导出（总结后继续导出用）")
    p.set_defaults(func=cmd_listen_finish)

    p = lsub.add_parser("stop", parents=[common, listen_state], help="停止监听但不总结/导出（记录保留在纪要中）")
    p.add_argument("--reason", default=None, help="结束原因（默认 stopped）")
    p.set_defaults(func=cmd_listen_stop)

    return parser


def main(argv: list[str] | None = None) -> int:
    use_utf8_stdio()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        result = args.func(args)
        emit(result)
        return 0
    except SkillError as exc:
        payload: dict[str, Any] = {
            "ok": False,
            "error": {"type": exc.kind, "message": exc.message},
        }
        if exc.hint:
            payload["error"]["hint"] = exc.hint
        if exc.details:
            payload["error"]["details"] = exc.details
        emit(payload)
        return exc.exit_code
    except KeyboardInterrupt:
        emit({"ok": False, "error": {"type": "interrupted", "message": "操作被中断。"}})
        return 130
    except Exception as exc:  # noqa: BLE001
        if os.getenv("WHIMNOTE_DEBUG"):
            import traceback

            traceback.print_exc()
        emit({"ok": False, "error": {"type": "internal", "message": f"{type(exc).__name__}: {exc}"}})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
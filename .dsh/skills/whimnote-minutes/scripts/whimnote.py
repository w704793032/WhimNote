#!/usr/bin/env python3
"""WhimNote agent skill CLI (v0.4.0): WhimNote personal assistant (today, inbox, tasks, reminders, calendar, recall, memory, trips, changes, agent turn) plus the original minutes workflow (listen/batch record -> summarize -> export -> verify, URL import, labels, JSONL backup/restore, events and checkpoints)."""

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
from urllib.parse import unquote, urlencode, urlparse

VERSION = "0.4.0"
DEFAULT_BASE_URL = "http://127.0.0.1:8000"
DEFAULT_TIMEOUT = 240
AI_HTTP_TIMEOUT = 420
POLL_SECONDS = 1.0
MAX_RECORDS = 120
MAX_CHUNK_CHARS = 4000
DEFAULT_MIN_RECORDS = 3
# 后端允许的消息标签（优先取 /api/config.labels.options；旧后端回退到该列表）。
DEFAULT_LABEL_OPTIONS: tuple[str, ...] = ("decision", "action", "evidence", "key", "question")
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

    # v0.5.1 起 WhimNote 访问口令已移除：不带口令即可访问本机服务。
    # 仍兼容旧版后端 / 显式口令：优先 WHIMNOTE_TOKEN，其次 `.env` 的 APP_ACCESS_TOKEN（如果还在）。
    token = (os.getenv("WHIMNOTE_TOKEN") or "").strip()
    token_source = "env:WHIMNOTE_TOKEN"
    if not token:
        token = (env_values.get("APP_ACCESS_TOKEN") or "").strip()
        token_source = f"env_file:{env_file.name}" if env_file else "missing"
    if not token:
        token_source = "not_required"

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
        if auth and self.settings.token:
            # 可选兼容：仅当显式提供 WHIMNOTE_TOKEN/APP_ACCESS_TOKEN 时发送（0.5.1+ 免口令，不带此头）。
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
            hint = "后端仍在要求访问口令（可能是 0.5.0 或更早版本）。请升级 WhimNote 后端到 0.5.1+；若必须兼容旧后端，可设置 WHIMNOTE_TOKEN 或 .env 的 APP_ACCESS_TOKEN。"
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

    def put(self, path: str, payload: dict[str, Any] | None = None, *, timeout: float = 60) -> Any:
        return self.request("PUT", path, payload or {}, timeout=timeout)

    def delete(self, path: str, *, timeout: float = 60) -> Any:
        return self.request("DELETE", path, timeout=timeout)

    def get_raw(
        self,
        path: str,
        *,
        timeout: float = 120,
        accept: str = "application/x-ndjson, application/json",
    ) -> tuple[bytes, dict[str, str]]:
        """原始 GET（用于 JSONL 备份下载等非 JSON 响应），返回 (bytes, 小写响应头)。"""
        url = self._url(path)
        headers = self._headers(True)
        headers["Accept"] = accept
        req = urlrequest.Request(url, method="GET", headers=headers)
        try:
            with urlrequest.urlopen(req, timeout=timeout) as response:
                body = response.read()
                resp_headers = {str(key).lower(): str(value) for key, value in response.headers.items()}
        except urlerror.HTTPError as exc:
            self._handle_http_error(exc, "GET", path)
        except (urlerror.URLError, TimeoutError, OSError) as exc:
            raise ServiceError(f"下载响应失败：{exc}", hint=start_hint(self.settings)) from exc
        return body, resp_headers

    def post_raw(
        self,
        path: str,
        body: bytes,
        *,
        content_type: str,
        timeout: float = 120,
        accept: str = "application/json",
    ) -> Any:
        """原始 POST（用于把 JSONL 备份文本提交给 /sessions/import），返回解析后的 JSON。"""
        url = self._url(path)
        headers = self._headers(True, content_type)
        headers["Accept"] = accept
        req = urlrequest.Request(url, data=body, method="POST", headers=headers)
        try:
            with urlrequest.urlopen(req, timeout=timeout) as response:
                raw = response.read()
        except urlerror.HTTPError as exc:
            self._handle_http_error(exc, "POST", path)
        except (urlerror.URLError, TimeoutError, OSError) as exc:
            raise ServiceError(f"提交数据失败：{exc}", hint=start_hint(self.settings)) from exc
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ServiceError(f"WhimNote 返回了非 JSON 响应（POST {path}）：{raw[:200]!r}") from exc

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
        "continued_from": session.get("continued_from") or None,
        "continued_from_title": session.get("continued_from_title") or None,
    }


def _continue_view(session: dict[str, Any] | None) -> dict[str, Any]:
    """输出中显式体现「继承自哪一场」；未继承时两个字段为 null。"""
    session = session or {}
    return {
        "session_id": session.get("continued_from") or None,
        "title": session.get("continued_from_title") or None,
    }


def _message_view(message: dict[str, Any] | None) -> dict[str, Any]:
    message = message or {}
    attachments: list[dict[str, Any]] = []
    for item in message.get("attachments") or []:
        if not isinstance(item, dict):
            continue
        attachments.append({
            "id": item.get("id"),
            "filename": item.get("filename") or item.get("orig_name"),
            "mime": item.get("mime"),
            "usage_mode": item.get("usage_mode"),
            "resolved_role": item.get("resolved_role") or item.get("role"),
            "parse_status": item.get("parse_status"),
            "parse_error": item.get("parse_error"),
            "vision_status": item.get("vision_status"),
            "caption": item.get("caption") or "",
        })
    labels_raw = message.get("labels")
    labels = [str(x) for x in labels_raw] if isinstance(labels_raw, list) else []
    return {
        "id": message.get("id"),
        "seq": message.get("seq"),
        "kind": message.get("kind"),
        "text": message.get("text") or "",
        "labels": labels,
        "source_url": message.get("source_url") or "",
        "source_title": message.get("source_title") or "",
        "created_at": message.get("created_at"),
        "attachments": attachments,
    }


def _checkpoint_view(checkpoint: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(checkpoint, dict):
        return None
    content = checkpoint.get("content")
    if not isinstance(content, dict):
        content = {}
    return {
        "id": checkpoint.get("id"),
        "session_id": checkpoint.get("session_id"),
        "covered_to_seq": checkpoint.get("covered_to_seq"),
        "content": content,
        "md": checkpoint.get("md") or "",
        "model": checkpoint.get("model"),
        "prompt_version": checkpoint.get("prompt_version"),
        "created_at": checkpoint.get("created_at"),
    }


def _title_from_url(url: str) -> str:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        host = ""
    return f"链接剪藏：{host}" if host else "链接剪藏"


def _label_options(config: dict[str, Any] | None) -> list[str]:
    """读取可用标签；兼容 `/config.labels.options` 为对象数组（[{value,label},...]）、字符串数组或 JSON 字符串。"""
    cfg = (config or {}).get("labels") if isinstance(config, dict) else None
    options: Any = cfg.get("options") if isinstance(cfg, dict) else None
    if isinstance(options, str):
        text = options.strip()
        if not text:
            options = None
        else:
            try:
                options = json.loads(text)
            except json.JSONDecodeError:
                options = [part.strip() for part in text.split(",") if part.strip()]
    if isinstance(options, dict):
        options = list(options.keys())
    if isinstance(options, list):
        cleaned: list[str] = []
        for item in options:
            if isinstance(item, dict):
                raw_value: Any = item.get("value")
                if raw_value is None:
                    raw_value = item.get("name")
                if raw_value is None:
                    raw_value = item.get("id")
            else:
                raw_value = item
            value = str(raw_value or "").strip().lower()
            if value and value not in cleaned:
                cleaned.append(value)
        if cleaned:
            return cleaned
    return list(DEFAULT_LABEL_OPTIONS)


def _parse_labels(raw: str | None, allowed: list[str]) -> list[str]:
    text = (raw if raw is not None else "").replace("，", ",").replace(";", ",").replace("；", ",")
    labels: list[str] = []
    for part in text.split(","):
        label = part.strip().lower()
        if not label:
            continue
        if label not in allowed:
            raise UsageError(
                f"未知标签 {label!r}；可用标签：{', '.join(allowed)}。",
                hint="标签会作为总结的高置信提示；清空用 --labels ''。",
                details={"unknown": label, "allowed": allowed},
            )
        if label not in labels:
            labels.append(label)
    return labels


def _safe_export_filename(name: str, fallback: str = "session_backup.jsonl") -> str:
    base = Path(str(name or "").replace("\\", "/")).name.strip()
    base = re.sub(r'[\x00-\x1f<>:"|?*]', "_", base).strip(" .")
    return base or fallback


def _filename_from_disposition(header_value: str | None, fallback: str) -> str:
    """解析 Content-Disposition 中的文件名，兼容 RFC 5987 filename*=UTF-8''... 与普通 filename。"""
    if not header_value:
        return _safe_export_filename(fallback)
    value = str(header_value)
    star = re.findall(r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)", value)
    if star:
        raw = star[-1].strip().strip('"')
        try:
            decoded = unquote(raw)
        except Exception:
            decoded = raw
        return _safe_export_filename(decoded, fallback)
    plain = re.findall(r'filename\s*=\s*"([^"]*)"', value) or re.findall(r"filename\s*=\s*([^;]+)", value)
    if plain:
        raw = plain[-1].strip().strip('"')
        # 有些服务把 UTF-8 文件名直接放进 header，urllib 会按 latin-1 解码；尝试还原。
        try:
            repaired = raw.encode("latin-1").decode("utf-8")
            if repaired:
                raw = repaired
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
        return _safe_export_filename(raw, fallback)
    return _safe_export_filename(fallback)


def _unique_file_target(target: Path) -> Path:
    if not target.exists():
        return target
    stem, suffix = target.stem, target.suffix
    counter = 2
    while True:
        candidate = target.with_name(f"{stem}-{counter}{suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def _resolve_backup_target(raw_out: str, filename: str) -> Path:
    raw_text = str(raw_out).strip()
    out_path = Path(raw_out).expanduser()
    if not out_path.is_absolute():
        out_path = (Path.cwd() / out_path).resolve()
    dir_like = raw_text.endswith(("/", "\\"))
    if out_path.exists():
        is_dir = out_path.is_dir()
    else:
        is_dir = dir_like or out_path.suffix.lower() != ".jsonl"
    safe_name = _safe_export_filename(filename)
    if is_dir:
        out_path.mkdir(parents=True, exist_ok=True)
        return _unique_target(out_path, safe_name)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    return _unique_file_target(out_path)


def _jsonl_stats(payload: bytes) -> dict[str, Any]:
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = payload.decode("utf-8", errors="replace")
    types: dict[str, int] = {}
    stats: dict[str, Any] = {
        "lines": 0,
        "parsed": 0,
        "invalid_lines": 0,
        "types": types,
        "messages": 0,
        "attachments": 0,
        "summary_artifacts": 0,
        "checkpoints": 0,
        "ai_documents": 0,
        "labels": 0,
        "files_included": 0,
        "header_ok": False,
    }
    header_checked = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        stats["lines"] += 1
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            stats["invalid_lines"] += 1
            continue
        if not isinstance(item, dict):
            stats["invalid_lines"] += 1
            continue
        stats["parsed"] += 1
        kind = str(item.get("type") or "unknown")
        types[kind] = types.get(kind, 0) + 1
        if not header_checked:
            header_checked = True
            stats["header_ok"] = (
                kind == "session"
                and str(item.get("format") or "") == "whimnote-session"
            )
        if kind == "message":
            stats["messages"] += 1
            message = item.get("message") if isinstance(item.get("message"), dict) else {}
            labels = message.get("labels")
            if isinstance(labels, list):
                stats["labels"] += len(labels)
        elif kind == "attachment":
            stats["attachments"] += 1
            attachment = item.get("attachment") if isinstance(item.get("attachment"), dict) else {}
            if attachment.get("data_base64"):
                stats["files_included"] += 1
        elif kind == "summary_artifact":
            stats["summary_artifacts"] += 1
        elif kind == "checkpoint":
            stats["checkpoints"] += 1
        elif kind == "ai_document":
            stats["ai_documents"] += 1
    return stats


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
    continue_from: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    warnings: list[str] = []
    continue_from = (continue_from or "").strip() or None
    if session_id:
        if new:
            raise UsageError("--session-id 与 --new 不能同时使用。")
        if continue_from:
            raise UsageError("--continue-from 仅用于新建纪要，不能与 --session-id 同时使用。", hint="要继承上一场请新建：去掉 --session-id，使用 --new（或直接不传目标参数）。")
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
    payload: dict[str, Any] = {
        "title": title or "未命名纪要",
        "context": context or None,
        "archive_current": bool(active),
    }
    if continue_from:
        payload["continue_from"] = continue_from
    try:
        created = client.post("/sessions", payload, timeout=60)
    except ServiceError as exc:
        if int((exc.details or {}).get("status") or 0) == 400:
            raise UsageError(
                f"创建纪要失败：{exc.message}",
                hint=exc.hint or "请检查标题、背景或 --continue-from 的纪要 ID 是否正确。",
                details=exc.details,
            ) from exc
        raise
    session = created.get("session") or {}
    for item in created.get("warnings") or []:
        text = str(item).strip()
        if text:
            warnings.append(text)
    if continue_from:
        got = str(session.get("continued_from") or "")
        if got != continue_from:
            warnings.append(
                f"已请求继承纪要 {continue_from}，但服务未确认继承（可能为旧版 WhimNote 或继承失败）；请核对新纪要的背景/要点。"
            )
    archived_id = active[0].get("id") if active else None
    if archived_id:
        warnings.append(f"已按 --archive-current 归档原进行中纪要 {archived_id}")
    action: dict[str, Any] = {
        "mode": "created",
        "archived_session_id": archived_id,
        "continued_from": session.get("continued_from") or None,
        "continued_from_title": session.get("continued_from_title") or None,
    }
    return session, action, warnings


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


def _json_list_field(value: Any) -> list[Any] | None:
    """兼容字段直接是 list 或 JSON 字符串（旧库/旧后端）；无法解析返回 None。"""
    if value is None:
        return None
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, list) else None
    return None


def _json_dict_field(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _summary_view(artifact: dict[str, Any] | None) -> dict[str, Any] | None:
    if not artifact:
        return None
    content = artifact.get("content_json") if isinstance(artifact.get("content_json"), dict) else {}
    return {
        "version": artifact.get("version"),
        "kind": artifact.get("kind"),
        "status": artifact.get("status"),
        "covered_from_seq": artifact.get("covered_from_seq"),
        "covered_to_seq": artifact.get("covered_to_seq"),
        "parent_id": artifact.get("parent_id"),
        "prompt_version": artifact.get("prompt_version"),
        "model": artifact.get("model"),
        "created_at": artifact.get("created_at"),
        "overview": content.get("overview") or "",
        "topics": content.get("topics") or [],
        "decisions": content.get("decisions") or [],
        "action_items": content.get("action_items") or [],
        "open_questions": content.get("open_questions") or [],
        "sources": content.get("sources") or [],
        "source_refs": _json_list_field(artifact.get("source_refs"))
        if artifact.get("source_refs") is not None
        else (_json_list_field(artifact.get("source_refs_json")) or []),
        "anchors": _json_list_field(artifact.get("anchors")) or [],
        "meta": _json_dict_field(artifact.get("meta")),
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


def _quote_present_in_html(quote: str, html_text: str, html_ws: str) -> bool:
    """核对总结引用引文是否出现在导出 HTML 中。

    后端生成 quote 时会把空白折叠为单个空格（如多行正文变成单行）；因此既做原文/转义精确匹配，
    也做空白归一化匹配；纯附件消息的 "[附件] a、b" 形式则退化为核对各附件文件名。
    """
    text = str(quote or "").strip()
    if not text:
        return True
    candidates = [text, html_lib.escape(text, quote=True)]
    normalized = re.sub(r"\s+", " ", text).strip()
    if normalized and normalized != text:
        candidates.extend([normalized, html_lib.escape(normalized, quote=True)])
    for candidate in candidates:
        if candidate and (candidate in html_text or candidate in html_ws):
            return True
    if text.startswith("[附件]"):
        names = [
            part.strip()
            for part in re.split(r"[、,，;；]", text[len("[附件]"):].strip())
            if part.strip()
        ]
        if names:
            return all(
                name in html_text or html_lib.escape(name, quote=True) in html_text
                for name in names
            )
    return False


_EXTERNAL_RESOURCE_RE = re.compile(
    r"<(?:script|link|img|iframe|source|video|audio|embed|object)\b[^>]*?\b(?:src|href)\s*=\s*(['\"])(?:(?:https?|file):)?//",
    re.IGNORECASE,
)
_EXTERNAL_URL_ATTR_RE = re.compile(
    r"<(?:script|link|img|iframe|source|video|audio|embed|object)\b[^>]*?\b(?:src|href)\s*=\s*(['\"])(?:https?|file):",
    re.IGNORECASE,
)


def verify_export(
    html_text: str,
    preview: dict[str, Any] | None,
    *,
    engine_used: str,
    session: dict[str, Any],
    minutes: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: Any = None, *, detail_on_ok: bool = False) -> None:
        item: dict[str, Any] = {"name": name, "ok": bool(ok)}
        if detail is not None and (not ok or detail_on_ok):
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
        html_ws = re.sub(r"\s+", " ", html_text)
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

        # --- v0.5: source quotes / source links ---
        artifact_for_refs: dict[str, Any] | None = None
        if isinstance(minutes, dict):
            candidate_artifact = minutes.get("artifact")
            if isinstance(candidate_artifact, dict):
                artifact_for_refs = candidate_artifact
        if artifact_for_refs is None:
            add(
                "source_refs_valid",
                True,
                {"checked": False, "refs": 0, "reason": "未获取到 /minutes 总结数据（旧服务或未提供），跳过来源引用核对。"},
                detail_on_ok=True,
            )
        else:
            raw_refs = artifact_for_refs.get("source_refs")
            if raw_refs is None:
                raw_refs = artifact_for_refs.get("source_refs_json")
            if raw_refs is None:
                add(
                    "source_refs_valid",
                    True,
                    {"checked": False, "refs": 0, "reason": "当前总结没有 source_refs 字段（旧服务或未生成引用），跳过引用核对。"},
                    detail_on_ok=True,
                )
            else:
                refs = _json_list_field(raw_refs)
                if refs is None:
                    add(
                        "source_refs_valid",
                        False,
                        {"refs": 0, "reason": "source_refs 不是列表，无法核对。", "raw_type": type(raw_refs).__name__},
                        detail_on_ok=True,
                    )
                elif not refs:
                    add(
                        "source_refs_valid",
                        True,
                        {"checked": False, "refs": 0, "reason": "当前总结没有引用（source_refs 为空），跳过引用核对。"},
                        detail_on_ok=True,
                    )
                else:
                    seq_set: set[int] = set()
                    for message in raw_messages:
                        try:
                            seq_value = message.get("seq")
                            if seq_value is not None:
                                seq_set.add(int(seq_value))
                        except (TypeError, ValueError):
                            continue
                    bad_seq: list[dict[str, Any]] = []
                    missing_quotes: list[dict[str, Any]] = []
                    refs_without_quote = 0
                    quotes_checked = 0
                    for index, ref in enumerate(refs):
                        if isinstance(ref, dict):
                            raw_seq = ref.get("seq")
                            quote = str(ref.get("quote") or "").strip()
                        elif isinstance(ref, (int, str)):
                            raw_seq = ref
                            quote = ""
                        else:
                            bad_seq.append({"index": index, "seq": None, "reason": "引用项不是对象/序号"})
                            continue
                        try:
                            seq_int = int(raw_seq)
                        except (TypeError, ValueError):
                            bad_seq.append({"index": index, "seq": raw_seq, "reason": "seq 不是整数"})
                            continue
                        if seq_int not in seq_set:
                            bad_seq.append({"index": index, "seq": seq_int, "reason": "seq 不在原始记录范围内"})
                            continue
                        if quote:
                            quotes_checked += 1
                            if not _quote_present_in_html(quote, html_text, html_ws):
                                missing_quotes.append({"seq": seq_int, "quote": quote[:120]})
                        else:
                            refs_without_quote += 1
                    add(
                        "source_refs_valid",
                        not bad_seq and not missing_quotes,
                        {
                            "refs": len(refs),
                            "quotes_checked": quotes_checked,
                            "refs_without_quote": refs_without_quote,
                            "bad_seq": bad_seq[:10],
                            "missing_quotes": missing_quotes[:10],
                        },
                        detail_on_ok=True,
                    )
        source_links = [
            str(message.get("source_url") or "").strip()
            for message in raw_messages
            if str(message.get("source_url") or "").strip()
        ]
        if not source_links:
            add(
                "source_links_preserved",
                True,
                {"checked": False, "links": 0, "reason": "当前会话没有 URL 剪藏来源（或旧服务未提供 source_url），跳过来源链接核对。"},
                detail_on_ok=True,
            )
        else:
            missing_links: list[str] = []
            for link in source_links:
                candidates = [link, html_lib.escape(link, quote=True), html_lib.escape(link)]
                if not any(candidate and candidate in html_text for candidate in candidates):
                    missing_links.append(link)
            add(
                "source_links_preserved",
                not missing_links,
                {"links": len(source_links), "missing": missing_links[:10]},
                detail_on_ok=True,
            )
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
    minutes = client.get(f"/sessions/{session_id}/minutes") if verify else None
    checks = verify_export(html_text, preview, engine_used=used, session=session, minutes=minutes) if verify else []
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


_SECRET_FIELD_RE = re.compile(r"(api[_-]?key|access[_-]?token|^token$|secret|password|credential|authorization|bearer)", re.IGNORECASE)


def _scrub_secret_fields(value: Any) -> Any:
    """防御性脱敏：即使后端诊断字段误把密钥带出来，输出里也替换为 ***（布尔/数字保留）。"""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if _SECRET_FIELD_RE.search(str(key)) and not isinstance(item, (bool, int, float, type(None))):
                cleaned[key] = "***"
            else:
                cleaned[key] = _scrub_secret_fields(item)
        return cleaned
    if isinstance(value, list):
        return [_scrub_secret_fields(item) for item in value]
    return value


def cmd_doctor(args: argparse.Namespace) -> dict[str, Any]:
    settings = load_settings(args)
    client = ApiClient(settings)
    checks: list[dict[str, Any]] = []
    warnings: list[str] = []
    root_ok = settings.root is not None
    checks.append({"name": "repo_root_detected", "ok": root_ok, "path": str(settings.root) if settings.root else None})
    if not root_ok:
        warnings.append("未定位到 WhimNote 仓库（backend/app/main.py）；如只需调用 API 仍可继续，若需启动后端请设置 WHIMNOTE_ROOT 或 --root。")
    # v0.5.1 起访问口令已移除：不再检查 token_configured；是否携带旧口令不影响访问。
    try:
        health = client.get("/health", timeout=10)
    except ServiceError as exc:
        raise ServiceError(exc.message, hint=start_hint(settings), details={"root": str(settings.root) if settings.root else None, "base_url": settings.base_url}) from exc
    config = client.get("/config", timeout=10)
    diagnostics: dict[str, Any] | None = None
    diagnostics_meta: dict[str, Any] = {"available": False}
    try:
        raw_diagnostics = client.get("/diagnostics", timeout=15)
        if isinstance(raw_diagnostics, dict):
            diagnostics = raw_diagnostics
        else:
            diagnostics_meta = {"available": False, "reason": "后端 /api/diagnostics 返回了非对象响应。"}
            warnings.append("后端诊断接口返回格式异常，已按原有检查项继续。")
    except ServiceError as exc:
        status = int((exc.details or {}).get("status") or 0)
        if status == 404:
            diagnostics_meta = {"available": False, "reason": "后端未提供 /api/diagnostics（旧版 WhimNote）；已按原有检查项继续。"}
        else:
            diagnostics_meta = {"available": False, "reason": f"诊断接口调用失败：{exc.message}"}
            warnings.append(f"无法读取后端诊断信息：{exc.message}")
    if diagnostics is not None:
        diagnostics_meta = {
            "available": True,
            "ok": diagnostics.get("ok"),
            "version": diagnostics.get("version"),
            "generated_at": diagnostics.get("generated_at"),
            "runtime": _scrub_secret_fields(diagnostics.get("runtime") or {}),
            "config": _scrub_secret_fields(diagnostics.get("config") or {}),
        }
        for item in diagnostics.get("checks") or []:
            if isinstance(item, dict):
                checks.append(item)
        for item in diagnostics.get("warnings") or []:
            text = str(item).strip()
            if text and text not in warnings:
                warnings.append(text)
        for item in checks:
            if not isinstance(item, dict) or item.get("ok"):
                continue
            severity = str(item.get("severity") or "").lower()
            message_text = str(item.get("message") or "").strip()
            if severity in ("error", "warn", "warning") and message_text:
                if any(message_text in existing for existing in warnings):
                    continue
                note = f"后端诊断项未通过（{item.get('name')}）：{message_text}"
                if note not in warnings:
                    warnings.append(note)
    deduped_warnings: list[str] = []
    for item in warnings:
        if item not in deduped_warnings:
            deduped_warnings.append(item)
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
        "token_optional": True,
        "token_configured": bool(settings.token),
        "health": health,
        "summary": {
            "min_records": summary_cfg.get("min_records"),
            "default_auto_seconds": summary_cfg.get("default_auto_seconds"),
            "auto_options": summary_cfg.get("auto_options"),
            "direct_max_tokens": summary_cfg.get("direct_max_tokens"),
            "map_max_tokens": summary_cfg.get("map_max_tokens"),
            "reduce_max_tokens": summary_cfg.get("reduce_max_tokens"),
            "reduce_fanout": summary_cfg.get("reduce_fanout"),
        },
        "llm": {
            "configured": llm_cfg.get("configured"),
            "mock": llm_cfg.get("mock"),
            "model_fast": llm_cfg.get("model_fast"),
            "model_strong": llm_cfg.get("model_strong"),
            "context_window": llm_cfg.get("context_window"),
        },
        "capabilities": config.get("capabilities") or {},
        "limits": config.get("limits") or {},
        "diagnostics": diagnostics_meta,
        "checks": checks,
        "warnings": deduped_warnings,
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
            "continued_from": item.get("continued_from") or None,
            "continued_from_title": item.get("continued_from_title") or None,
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
        "summary_job": body.get("summary_job"),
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
        continue_from=None,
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
        "message": _message_view(message),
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
        "continued_from": state.get("continued_from") or None,
        "continued_from_title": state.get("continued_from_title") or None,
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
    continue_from = (getattr(args, "continue_from", None) or "").strip() or None
    if getattr(args, "session_id", None) and continue_from:
        raise UsageError(
            "--continue-from 仅用于新建监听，不能与 --session-id 同时使用。",
            hint="要接着已有纪要记录用 --session-id；要继承上一场并新建用 --new --continue-from <id>。",
        )
    create_new = bool(getattr(args, "new", False)) or bool(continue_from)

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
    elif create_new:
        title = (getattr(args, "title", None) or "").strip() or (_derive_title(initial_text_for_title) if initial_text_for_title else "") or "未命名纪要"
        title_auto = not bool((getattr(args, "title", None) or "").strip()) and not bool(initial_text_for_title)
        context = (getattr(args, "context", None) or "").strip() or None
        session, action, session_warnings = _resolve_target_session(
            client,
            session_id=None,
            new=True,
            title=title,
            context=context,
            archive_current=bool(args.archive_current),
            continue_from=continue_from,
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
        "continued_from": session.get("continued_from") or None,
        "continued_from_title": session.get("continued_from_title") or None,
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
        "continued_from": _continue_view(new_state),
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


# --------------------------------------------------------------------------- #
# v0.5: URL import, labels, JSONL backup/restore, events, checkpoint
# --------------------------------------------------------------------------- #


def _error_status(exc: SkillError) -> int:
    try:
        return int((exc.details or {}).get("status") or 0)
    except (TypeError, ValueError):
        return 0


def _parse_version(value: str | None) -> tuple[int, ...]:
    parts = re.findall(r"\d+", str(value or ""))
    return tuple(int(part) for part in parts[:4])


def _version_at_least(value: str | None, minimum: str) -> bool:
    current = _parse_version(value)
    wanted = _parse_version(minimum)
    if not current:
        return False
    return current >= wanted


def _find_message_id_by_seq(client: ApiClient, session_id: str, seq: int) -> str | None:
    preview = client.get(f"/sessions/{session_id}/preview")
    for message in preview.get("raw_messages") or []:
        if isinstance(message, dict) and message.get("seq") == seq and message.get("id"):
            return str(message["id"])
    try:
        query = urlencode({"session_id": session_id})
        body = client.get(f"/messages?{query}&limit=500")
    except SkillError:
        return None
    for message in body.get("items") or []:
        if isinstance(message, dict) and message.get("seq") == seq and message.get("id"):
            return str(message["id"])
    return None


def _map_import_url_error(exc: ServiceError, created_session: dict[str, Any] | None = None) -> SkillError:
    status = _error_status(exc)
    details = dict(exc.details or {})
    if created_session:
        details.setdefault("session_id", created_session.get("id"))
    if status == 400:
        return UsageError(
            f"URL 剪藏请求被拒绝：{exc.message}",
            hint="请检查链接是否为可公开访问的 http(s) 网页、URL 剪藏是否开启，或目标纪要是否仍在进行中。",
            details=details,
        )
    if status == 409:
        return UsageError(
            f"URL 剪藏出现会话状态冲突：{exc.message}",
            hint="先用 sessions 查看进行中的纪要，再决定追加、归档新建或另选目标。",
            details=details,
        )
    if status in (404, 405):
        return ServiceError(
            exc.message,
            hint="当前 WhimNote 后端可能不支持 URL 剪藏（需要 0.5.0+），或目标纪要不存在。",
            details=details,
        )
    if status == 413:
        return UsageError(
            f"页面内容超过 URL 剪藏上限：{exc.message}",
            hint="可改用文字/文件记录，或调整后端 URL_IMPORT_MAX_CHARS。",
            details=details,
        )
    if status == 422:
        return UsageError(
            f"链接没有可提取的正文：{exc.message}",
            hint="请确认页面可公开访问，或改为手动粘贴正文/上传文件；不要编造正文。",
            details=details,
        )
    if status == 502:
        hint = "网页抓取或正文抽取失败：请检查链接是否可访问、稍后重试，或改用文字/文件记录。"
        if created_session:
            hint += f" 新纪要已创建（session_id={created_session.get('id')}），可重试 import-url --session-id 或继续用该纪要记录。"
        return ServiceError(exc.message, hint=hint, details=details)
    return ServiceError(exc.message, details=details)


def cmd_import_url(args: argparse.Namespace) -> dict[str, Any]:
    raw_url = (getattr(args, "url", None) or "").strip()
    parsed = urlparse(raw_url)
    if not raw_url or parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise UsageError(
            f"URL 不合法：{raw_url!r}",
            hint="只支持 http:// 或 https:// 的网页链接；不要传本地路径或其它协议。",
            details={"url": raw_url},
        )
    session_id = (getattr(args, "session_id", None) or "").strip() or None
    new_flag = bool(getattr(args, "new", False))
    archive_current = bool(getattr(args, "archive_current", False))
    continue_from = (getattr(args, "continue_from", None) or "").strip() or None
    if session_id and new_flag:
        raise UsageError("--session-id 与 --new 不能同时使用。")
    if session_id and archive_current:
        raise UsageError("--session-id 与 --archive-current 不能同时使用。")
    if session_id and continue_from:
        raise UsageError("--continue-from 仅用于新建，不能与 --session-id 同时使用。")
    if archive_current and not (new_flag or continue_from):
        raise UsageError(
            "--archive-current 需要与 --new（或 --continue-from）一起使用。",
            hint="不传 --session-id/--new 时沿用后端路由，不会归档当前纪要。",
        )
    create_new = new_flag or bool(continue_from)
    user_title = (getattr(args, "title", None) or "").strip()
    context = (getattr(args, "context", None) or "").strip() or None
    _, client, config = _connect(args)
    capabilities = config.get("capabilities") or {}
    if "url_import" not in capabilities:
        try:
            health = client.get("/health", timeout=10)
        except SkillError:
            health = {}
        version = str((health or {}).get("version") or "") if isinstance(health, dict) else ""
        if version and not _version_at_least(version, "0.5.0"):
            raise ServiceError(
                f"当前 WhimNote 后端版本为 {version}，不支持 URL 剪藏（需要 0.5.0+）。",
                hint="请升级 WhimNote 后端后重试，或改用文字/文件记录。",
                details={"version": version},
            )
    elif capabilities.get("url_import") is False:
        raise UsageError(
            "URL 剪藏已在后端关闭（URL_IMPORT_ENABLED=0）。",
            hint="请让用户在 .env 开启 URL_IMPORT_ENABLED=1 并重启后端，或改用文字/文件记录。",
        )
    warnings: list[str] = []
    session: dict[str, Any] | None = None
    action: dict[str, Any]
    payload: dict[str, Any] = {"url": raw_url}
    if session_id:
        session, action, session_warnings = _resolve_target_session(
            client,
            session_id=session_id,
            new=False,
            title=user_title,
            context=context,
            archive_current=False,
        )
        warnings.extend(session_warnings)
        payload["session_id"] = session_id
        if user_title:
            payload["title"] = user_title
    elif create_new:
        title = user_title or _title_from_url(raw_url)
        session, action, session_warnings = _resolve_target_session(
            client,
            session_id=None,
            new=True,
            title=title,
            context=context,
            archive_current=archive_current,
            continue_from=continue_from,
        )
        warnings.extend(session_warnings)
        payload["session_id"] = str(session.get("id"))
    else:
        action = {"mode": "auto", "archived_session_id": None}
        if user_title:
            payload["title"] = user_title
    created_session = session if action.get("mode") == "created" else None
    try:
        response = client.post("/import/url", payload, timeout=max(120.0, float(args.timeout)))
    except ServiceError as exc:
        raise _map_import_url_error(exc, created_session=created_session) from exc
    raw_message = response.get("message") if isinstance(response.get("message"), dict) else {}
    raw_session = response.get("session") if isinstance(response.get("session"), dict) else None
    out_session: dict[str, Any] | None = raw_session or session
    if created_session and out_session is not None:
        if not out_session.get("continued_from") and created_session.get("continued_from"):
            out_session = {
                **out_session,
                "continued_from": created_session.get("continued_from"),
                "continued_from_title": created_session.get("continued_from_title"),
            }
    if action.get("mode") == "auto":
        if out_session is not None:
            action = {"mode": "auto", "archived_session_id": None, "routed_to": "active_session"}
        else:
            action = {"mode": "auto", "archived_session_id": None, "routed_to": "unassigned"}
    source_raw = response.get("source") if isinstance(response.get("source"), dict) else {}
    source = {
        "url": source_raw.get("url") or raw_url,
        "final_url": source_raw.get("final_url") or None,
        "title": source_raw.get("title") or None,
        "excerpt": source_raw.get("excerpt") or "",
        "chars": source_raw.get("chars"),
        "truncated": bool(source_raw.get("truncated")),
    }
    if source["truncated"]:
        warnings.append("页面正文超过长度上限，已截断保存；原始记录中保留了来源链接，可回原页面查看全文。")
    for item in response.get("warnings") or []:
        text = str(item).strip()
        if text and text not in warnings:
            warnings.append(text)
    return {
        "ok": True,
        "command": "import-url",
        "skill_version": VERSION,
        "session_action": action,
        "session": _compact_session(out_session) if out_session else None,
        "message": _message_view(raw_message),
        "source": source,
        "continued_from": _continue_view(out_session or created_session),
        "warnings": warnings,
    }


def cmd_label(args: argparse.Namespace) -> dict[str, Any]:
    message_id = (getattr(args, "message_id", None) or "").strip() or None
    session_id = (getattr(args, "session_id", None) or "").strip() or None
    seq = getattr(args, "seq", None)
    if message_id and (session_id or seq is not None):
        raise UsageError("--message-id 与 --session-id/--seq 不能同时使用。")
    if session_id and seq is None:
        raise UsageError("使用 --session-id 时还需 --seq N 指定消息序号。")
    if seq is not None and not session_id:
        raise UsageError("--seq 需要与 --session-id 一起使用。")
    if not message_id and not session_id:
        raise UsageError("需要 --message-id ID，或 --session-id ID 与 --seq N。", hint="先用 status / events 找到消息 ID 或 seq。")
    if seq is not None:
        try:
            seq_int = int(seq)
        except (TypeError, ValueError):
            raise UsageError(f"--seq 必须是正整数：{seq!r}") from None
        if seq_int <= 0:
            raise UsageError("--seq 必须是正整数（从 1 开始）。")
        seq = seq_int
    raw_labels = getattr(args, "labels", None)
    if raw_labels is None:
        raise UsageError("需要 --labels：逗号分隔标签（如 decision,key）；清空用 --labels '' 或只写 --labels。")
    _, client, config = _connect(args)
    allowed = _label_options(config)
    labels = _parse_labels(raw_labels, allowed)
    target_message_id = message_id
    if session_id and target_message_id is None:
        target_message_id = _find_message_id_by_seq(client, session_id, int(seq))
        if not target_message_id:
            raise UsageError(
                f"纪要 {session_id} 中没有 seq={seq} 的消息。",
                hint="运行 status 或 events 核对 seq；seq 从 1 开始且只存在于纪要内消息。",
                details={"session_id": session_id, "seq": seq},
            )
    assert target_message_id is not None
    try:
        response = client.put(f"/messages/{target_message_id}/labels", {"labels": labels}, timeout=60)
    except ServiceError as exc:
        status = _error_status(exc)
        if status == 400:
            raise UsageError(
                f"标签设置被后端拒绝：{exc.message}",
                hint=f"可用标签：{', '.join(allowed)}；清空用 --labels ''。",
                details=exc.details,
            ) from exc
        if status == 404:
            detail_text = str((exc.details or {}).get("detail") or exc.message)
            if "消息不存在" in detail_text or "message not found" in detail_text.lower():
                raise UsageError(
                    f"消息不存在：{target_message_id}",
                    hint="运行 status 或 events 确认消息 ID / seq。",
                    details=exc.details,
                ) from exc
            raise ServiceError(
                exc.message,
                hint="当前后端可能不支持消息标签（需要 WhimNote 0.5.0+），或消息不存在。",
                details=exc.details,
            ) from exc
        raise
    message = response.get("message") if isinstance(response.get("message"), dict) else {}
    if not message.get("id"):
        message = {**message, "id": target_message_id, "labels": list(labels)}
    message_view = _message_view(message)
    return {
        "ok": True,
        "command": "label",
        "message": message_view,
        "labels": message_view.get("labels") or labels,
        "warnings": [],
    }


def cmd_backup(args: argparse.Namespace) -> dict[str, Any]:
    session_id = (getattr(args, "session_id", None) or "").strip()
    if not session_id:
        raise UsageError("--session-id 不能为空。")
    raw_out = (getattr(args, "out", None) or "").strip()
    if not raw_out:
        raise UsageError("--out 不能为空（备份文件路径或目录）。")
    _, client, _ = _connect(args)
    session = client.get(f"/sessions/{session_id}").get("session") or {}
    include_files = not bool(getattr(args, "no_files", False))
    query = urlencode({"include_files": 1 if include_files else 0})
    try:
        payload, headers = client.get_raw(
            f"/sessions/{session_id}/export/jsonl?{query}", timeout=max(180.0, float(args.timeout))
        )
    except ServiceError as exc:
        if _error_status(exc) == 404:
            raise ServiceError(
                exc.message,
                hint="当前后端可能不支持 JSONL 会话备份（需要 WhimNote 0.5.0+），或纪要不存在。",
                details=exc.details,
            ) from exc
        raise
    warnings: list[str] = []
    stats = _jsonl_stats(payload)
    if stats.get("parsed", 0) == 0:
        raise ServiceError(
            "后端返回的备份内容不是有效 JSONL（未解析到任何事件），未写入文件。",
            hint="请确认纪要状态与后端版本后重试。",
            details={"session_id": session_id, "bytes": len(payload)},
        )
    if stats.get("invalid_lines"):
        warnings.append(f"备份中有 {stats['invalid_lines']} 行不是有效 JSONL（文件已原样保存，统计时跳过）。")
    if not stats.get("header_ok"):
        warnings.append("备份首行不是 session 事件或 format 不是 whimnote-session；文件可能不是标准 WhimNote 会话备份。")
    title_part = re.sub(r'[\\/:*?"<>|\r\n]+', "_", str(session.get("title") or "会话")).strip()[:40] or "会话"
    fallback_name = f"{time.strftime('%Y-%m-%d')}_{title_part}_{session_id[-6:]}_会话备份.jsonl"
    filename = _filename_from_disposition(headers.get("content-disposition"), fallback_name)
    target = _resolve_backup_target(raw_out, filename)
    temp = target.with_name(target.name + f".part-{uuid.uuid4().hex[:6]}")
    try:
        temp.write_bytes(payload)
        os.replace(temp, target)
    finally:
        if temp.exists():
            try:
                temp.unlink()
            except OSError:
                pass
    abs_path = str(target.resolve())
    return {
        "ok": True,
        "command": "backup",
        "session_id": session_id,
        "session": _compact_session(session),
        "path": abs_path,
        "file": abs_path,
        "filename": target.name,
        "bytes": len(payload),
        "include_files": include_files,
        "stats": stats,
        "warnings": warnings,
    }


def cmd_restore(args: argparse.Namespace) -> dict[str, Any]:
    raw_file = (getattr(args, "file", None) or "").strip()
    if not raw_file:
        raise UsageError("--file 不能为空。")
    file_path = Path(raw_file).expanduser()
    if not file_path.is_absolute():
        file_path = (Path.cwd() / file_path).resolve()
    if not file_path.is_file():
        raise UsageError(f"备份文件不存在：{file_path}")
    activate = bool(getattr(args, "activate", False))
    archive_current = bool(getattr(args, "archive_current", False))
    if archive_current and not activate:
        raise UsageError(
            "--archive-current 需要与 --activate 一起使用。",
            hint="只导入为归档纪要时不需要 --archive-current；要把导入的纪要设为进行中并归档当前纪要，请同时传 --activate --archive-current。",
        )
    try:
        payload = file_path.read_bytes()
    except OSError as exc:
        raise UsageError(f"无法读取备份文件：{file_path}（{exc}）") from exc
    if not payload.strip():
        raise UsageError(f"备份文件为空：{file_path}")
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise UsageError(f"备份文件不是 UTF-8 文本 JSONL：{file_path}") from exc
    first_event: Any = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            first_event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise UsageError(
                f"备份文件首行不是有效 JSON：{exc}",
                hint="请使用 backup 或 WhimNote 导出的 *_会话备份.jsonl。",
                details={"file": str(file_path)},
            ) from exc
        break
    if not isinstance(first_event, dict) or first_event.get("type") != "session":
        raise UsageError(
            "不是 WhimNote 会话备份 JSONL（首行缺少 type=session 事件）。",
            hint="请选择由 WhimNote 0.5.0+ 导出的 *_会话备份.jsonl。",
            details={"file": str(file_path)},
        )
    fmt = first_event.get("format")
    if fmt and fmt != "whimnote-session":
        raise UsageError(f"不支持的备份格式：{fmt!r}。", hint="期望 format=whimnote-session。")
    _, client, config = _connect(args)
    limits = config.get("limits") or {}
    max_mb = limits.get("import_max_mb") if isinstance(limits, dict) else None
    try:
        if max_mb and len(payload) > float(max_mb) * 1024 * 1024:
            raise UsageError(
                f"备份文件超过导入上限（{float(max_mb):g} MB）：{len(payload) / 1024 / 1024:.1f} MB。",
                hint="可先用 backup --no-files 导出不含附件的较小备份，或调大后端 IMPORT_MAX_MB。",
            )
    except (TypeError, ValueError):
        pass
    query = urlencode({"activate": 1 if activate else 0, "archive_current": 1 if archive_current else 0})
    try:
        response = client.post_raw(
            f"/sessions/import?{query}",
            payload,
            content_type="application/x-ndjson; charset=utf-8",
            timeout=max(180.0, float(args.timeout)),
        )
    except ServiceError as exc:
        status = _error_status(exc)
        if status == 409:
            active_sessions: list[dict[str, Any]] = []
            try:
                items = client.get("/sessions").get("items") or []
                active_sessions = [_compact_session(item) for item in items if item.get("status") == "active"]
            except SkillError:
                pass
            raise DecisionRequired(
                "已有进行中的纪要，导入并激活会发生单 active 冲突；本次未导入任何内容。",
                hint="请询问用户：保留当前纪要（去掉 --activate，只导入为归档纪要），或明确同意归档当前纪要后导入并激活（--activate --archive-current）。",
                details={
                    "active_sessions": active_sessions,
                    "options": [
                        {"action": "import_archived", "flag": "去掉 --activate（仅导入为归档纪要）"},
                        {"action": "archive_current_and_activate", "flag": "--activate --archive-current"},
                    ],
                    "backend_detail": (exc.details or {}).get("detail"),
                },
            ) from exc
        if status in (400, 413):
            raise UsageError(
                f"备份文件被后端拒绝：{exc.message}",
                hint="请确认文件是完整的 WhimNote 会话备份 JSONL，且未超过导入大小上限。",
                details=exc.details,
            ) from exc
        if status == 404:
            raise ServiceError(
                exc.message,
                hint="当前后端可能不支持 JSONL 会话导入（需要 WhimNote 0.5.0+）。",
                details=exc.details,
            ) from exc
        raise
    session = response.get("session") if isinstance(response.get("session"), dict) else {}
    stats_raw = response.get("stats")
    stats = stats_raw if isinstance(stats_raw, dict) and stats_raw else _jsonl_stats(payload)
    warnings = [str(item).strip() for item in (response.get("warnings") or []) if str(item).strip()]
    return {
        "ok": True,
        "command": "restore",
        "file": str(file_path),
        "bytes": len(payload),
        "session": _compact_session(session),
        "session_action": {
            "mode": "restored",
            "activated": activate,
            "archived_current": archive_current,
        },
        "stats": stats,
        "warnings": warnings,
    }


def cmd_events(args: argparse.Namespace) -> dict[str, Any]:
    params: dict[str, Any] = {}
    session_id = (getattr(args, "session_id", None) or "").strip() or None
    if session_id:
        params["session_id"] = session_id
    after_id = getattr(args, "after_id", None)
    if after_id is not None:
        try:
            after_int = int(after_id)
        except (TypeError, ValueError):
            raise UsageError(f"--after-id 必须是 >= 0 的整数：{after_id!r}") from None
        if after_int < 0:
            raise UsageError("--after-id 必须 >= 0。")
        params["after_id"] = after_int
    limit = getattr(args, "limit", None)
    if limit is not None:
        try:
            limit_int = int(limit)
        except (TypeError, ValueError):
            raise UsageError(f"--limit 必须是 1–500 的整数：{limit!r}") from None
        if not (1 <= limit_int <= 500):
            raise UsageError("--limit 需在 1–500 之间。")
        params["limit"] = limit_int
    _, client, _ = _connect(args)
    path = "/events/recent" + (f"?{urlencode(params)}" if params else "")
    try:
        body = client.get(path, timeout=60)
    except ServiceError as exc:
        if _error_status(exc) == 404:
            raise ServiceError(
                exc.message,
                hint="当前后端可能不支持 /api/events/recent（需要 WhimNote 0.5.0+）。",
                details=exc.details,
            ) from exc
        raise
    events_raw = body.get("events") if isinstance(body, dict) else []
    events = events_raw if isinstance(events_raw, list) else []
    return {
        "ok": True,
        "command": "events",
        "session_id": session_id,
        "events": events,
        "count": len(events),
        "latest_id": body.get("latest_id") if isinstance(body, dict) else None,
        "warnings": [],
    }


def cmd_checkpoint(args: argparse.Namespace) -> dict[str, Any]:
    session_id = (getattr(args, "session_id", None) or "").strip()
    if not session_id:
        raise UsageError("--session-id 不能为空。")
    _, client, _ = _connect(args)
    force = bool(getattr(args, "force", False))
    try:
        response = client.post(
            f"/sessions/{session_id}/checkpoint", {"force": force}, timeout=max(120.0, float(args.timeout))
        )
    except ServiceError as exc:
        status = _error_status(exc)
        if status in (400, 409):
            raise UsageError(
                f"无法生成 checkpoint：{exc.message}",
                hint="纪要可能已归档、记录不足，或正被其它任务占用；可先 status 查看后再试。",
                details=exc.details,
            ) from exc
        if status == 404:
            raise ServiceError(
                exc.message,
                hint="纪要不存在，或当前后端不支持 checkpoint（需要 WhimNote 0.5.0+）。",
                details=exc.details,
            ) from exc
        if status == 502:
            raise ServiceError(
                exc.message,
                hint="生成 checkpoint 的模型调用失败；可稍后重试（continue_from 通常会自动回退确定性要点，或稍后重新 checkpoint）。",
                details=exc.details,
            ) from exc
        raise
    session = response.get("session") if isinstance(response.get("session"), dict) else {}
    if not session:
        try:
            session = client.get(f"/sessions/{session_id}").get("session") or {}
        except SkillError:
            session = {}
    checkpoint = _checkpoint_view(response.get("checkpoint"))
    warnings: list[str] = []
    if checkpoint is None:
        warnings.append("后端未返回 checkpoint（可能记录不足或无需生成）；可稍后重试。")
    return {
        "ok": True,
        "command": "checkpoint",
        "session": _compact_session(session),
        "checkpoint": checkpoint,
        "warnings": warnings,
    }


def cmd_run(args: argparse.Namespace) -> dict[str, Any]:
    settings, client, config = _connect(args)
    min_records = int(((config.get("summary") or {}).get("min_records")) or DEFAULT_MIN_RECORDS)
    if getattr(args, "session_id", None) and getattr(args, "archive_current", False):
        raise UsageError("--session-id 与 --archive-current 不能同时使用（前者追加，后者归档新建）。")
    continue_from = (getattr(args, "continue_from", None) or "").strip() or None
    if continue_from and getattr(args, "session_id", None):
        raise UsageError(
            "--continue-from 仅用于新建纪要，不能与 --session-id 同时使用。",
            hint="追加到已有纪要请去掉 --continue-from；继承上一场请去掉 --session-id（可加 --archive-current 归档当前纪要）。",
        )
    batch = load_batch_input(args, config, min_records=min_records)
    warnings = list(batch.warnings)
    session, action, session_warnings = _resolve_target_session(
        client,
        session_id=getattr(args, "session_id", None),
        new=not bool(getattr(args, "session_id", None)),
        title=batch.title,
        context=batch.context,
        archive_current=bool(getattr(args, "archive_current", False)),
        continue_from=continue_from,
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
        "continued_from": _continue_view(summary_session),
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
    minutes: dict[str, Any] | None = None
    session: dict[str, Any] = {}
    engine_used = "ai" if args.engine == "ai" else "standard"
    warnings: list[str] = []
    if args.session_id:
        _, client, _ = _connect(args)
        session = client.get(f"/sessions/{args.session_id}").get("session") or {}
        preview = client.get(f"/sessions/{args.session_id}/preview")
        minutes = client.get(f"/sessions/{args.session_id}/minutes")
    else:
        warnings.append("未提供 --session-id，只做了结构与离线自包含校验，未逐条核对原始记录/配图/来源引用与来源链接。")
    checks = verify_export(html_text, preview, engine_used=engine_used, session=session, minutes=minutes)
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



# --------------------------------------------------------------------------- #
# v0.4.0：个人助理命令（与纪要命令共存；全部走 /api，免口令）
# --------------------------------------------------------------------------- #

def _v06_client(args: argparse.Namespace) -> ApiClient:
    return ApiClient(load_settings(args))


def _v06_query(path: str, *, method: str = "GET", payload: dict[str, Any] | None = None, args: argparse.Namespace) -> dict[str, Any]:
    client = _v06_client(args)
    result = client.request(method, path, payload, timeout=getattr(args, "timeout", 60))
    return result if isinstance(result, dict) else {"data": result}


def cmd_v06_today(args: argparse.Namespace) -> dict[str, Any]:
    path = "/today" + (f"?date={urlencode({"date": args.date})}" if getattr(args, "date", None) else "")
    return {"ok": True, "today": _v06_query(path, args=args)}


def cmd_v06_inbox(args: argparse.Namespace) -> dict[str, Any]:
    action = args.inbox_action
    if action == "add":
        res = _v06_query("/inbox", method="POST", payload={"text": args.text}, args=args)
        return {"ok": True, "message": res.get("message"), "job_id": res.get("job_id")}
    if action == "keep" or action == "archive":
        res = _v06_query(f"/inbox/{args.message_id}/{action}", method="POST", args=args)
        return {"ok": True, "message": res.get("message")}
    query = urlencode({"state": args.state, "limit": args.limit})
    return {"ok": True, "items": _v06_query(f"/inbox?{query}", args=args).get("items", [])}


def cmd_v06_tasks(args: argparse.Namespace) -> dict[str, Any]:
    action = args.task_action
    if action == "list":
        query = urlencode({"view": args.view, "date_from": args.date_from or "", "date_to": args.date_to or ""})
        return {"ok": True, "tasks": _v06_query(f"/tasks?{query}", args=args).get("tasks", [])}
    if action == "create":
        payload = {"title": args.title, "kind": args.kind, "detail": args.detail or "", "priority": args.priority}
        if args.due_at: payload["due_at"] = args.due_at
        if args.counterparty: payload["counterparty"] = args.counterparty
        if args.remind_at: payload["remind_at"] = args.remind_at
        res = _v06_query("/tasks", method="POST", payload=payload, args=args)
        return {"ok": True, "task": res.get("task"), "reminder": res.get("reminder")}
    if action == "complete":
        res = _v06_query(f"/tasks/{args.task_id}/complete", method="POST", args=args)
        return {"ok": True, "task": res.get("task")}
    raise UsageError(f"未知任务操作：{action}")


def cmd_v06_reminders(args: argparse.Namespace) -> dict[str, Any]:
    action = args.reminder_action
    if action == "list":
        query = urlencode({"status": args.status or ""})
        return {"ok": True, "reminders": _v06_query(f"/reminders?{query}", args=args).get("reminders", [])}
    if action == "create":
        payload = {"text": args.text, "remind_at": args.remind_at}
        if args.recurrence: payload["recurrence_rule"] = args.recurrence
        res = _v06_query("/reminders", method="POST", payload=payload, args=args)
        return {"ok": True, "reminder": res.get("reminder")}
    if action in ("snooze", "done", "dismiss"):
        endpoint = "done" if action == "done" else action
        if action == "dismiss":
            res = _v06_query(f"/reminders/{args.reminder_id}", method="DELETE", args=args)
        else:
            res = _v06_query(f"/reminders/{args.reminder_id}/{endpoint}", method="POST", payload={"minutes": args.minutes} if action == "snooze" else None, args=args)
        return {"ok": True, "reminder": res.get("reminder")}
    raise UsageError(f"未知提醒操作：{action}")


def cmd_v06_events(args: argparse.Namespace) -> dict[str, Any]:
    action = args.event_action
    if action == "list":
        query = urlencode({"from": args.from_ts or "", "to": args.to_ts or ""})
        return {"ok": True, "events": _v06_query(f"/calendar/events?{query}", args=args).get("events", [])}
    if action == "create":
        payload = {"title": args.title, "start_at": args.start_at, "end_at": args.end_at}
        if args.location: payload["location"] = args.location
        if args.notes: payload["notes"] = args.notes
        res = _v06_query("/calendar/events", method="POST", payload=payload, args=args)
        return {"ok": True, "event": res.get("event"), "conflicts": res.get("conflicts", [])}
    raise UsageError(f"未知日程操作：{action}")


def cmd_v06_recall(args: argparse.Namespace) -> dict[str, Any]:
    payload = {"query": args.query}
    if args.types: payload["types"] = args.types.split(",")
    return {"ok": True, "result": _v06_query("/recall", method="POST", payload=payload, args=args)}


def cmd_v06_memory(args: argparse.Namespace) -> dict[str, Any]:
    action = args.memory_action
    if action == "list":
        query = urlencode({"status": args.status, "subject": args.subject or "", "q": args.q or ""})
        return {"ok": True, "memories": _v06_query(f"/memory?{query}", args=args).get("memories", [])}
    if action == "remember":
        payload = {"content": args.content, "kind": args.kind, "subject": args.subject or ""}
        if args.source_message_id:
            payload["source_refs"] = [{"type": "message", "id": args.source_message_id}]
        res = _v06_query("/memory", method="POST", payload=payload, args=args)
        return {"ok": True, "memory": res.get("memory")}
    if action == "forget":
        res = _v06_query(f"/memory/{args.memory_id}", method="DELETE", args=args)
        return {"ok": True, "memory": res.get("memory")}
    raise UsageError(f"未知记忆操作：{action}")


def cmd_v06_changes(args: argparse.Namespace) -> dict[str, Any]:
    action = args.change_action
    if action == "list":
        query = urlencode({"status": args.status or "", "origin": args.origin or "", "limit": args.limit})
        return {"ok": True, "changes": _v06_query(f"/changes?{query}", args=args).get("changes", [])}
    res = _v06_query(f"/changes/{args.change_id}/{action}", method="POST", args=args)
    return {"ok": True, "change": res.get("change")}


def cmd_v06_agent(args: argparse.Namespace) -> dict[str, Any]:
    payload = {"text": args.text}
    if args.thread_id: payload["thread_id"] = args.thread_id
    res = _v06_query("/agent/turns", method="POST", payload=payload, args=args)
    return {"ok": True, "thread_id": res.get("thread_id"), "reply": res.get("reply"), "change_sets": res.get("change_sets", [])}


def cmd_v06_trips(args: argparse.Namespace) -> dict[str, Any]:
    action = args.trip_action
    if action == "list":
        return {"ok": True, "trips": _v06_query("/trips", args=args).get("trips", [])}
    if action == "create":
        brief = json.loads(args.brief) if args.brief else {}
        if args.destination: brief["destination"] = args.destination
        if args.start_date: brief["start_date"] = args.start_date
        if args.days: brief["days"] = args.days
        if args.departure_city: brief["departure_city"] = args.departure_city
        res = _v06_query("/trips", method="POST", payload={"title": args.title, "brief": brief, "auto_start": True}, args=args)
        return {"ok": True, "trip": res.get("trip"), "thread_id": res.get("thread_id"), "job_id": res.get("job_id")}
    if not args.trip_id:
        raise UsageError("需要 --trip-id")
    if action == "get":
        return {"ok": True, **_v06_query(f"/trips/{args.trip_id}", args=args)}
    if action == "chat":
        return {"ok": True, **_v06_query(f"/trips/{args.trip_id}/chat", method="POST", payload={"message": args.message}, args=args)}
    if action == "apply-to-calendar":
        return {"ok": True, **_v06_query(f"/trips/{args.trip_id}/apply-to-calendar", method="POST", payload={}, args=args)}
    if action == "undo":
        return {"ok": True, **_v06_query(f"/trips/{args.trip_id}/undo", method="POST", args=args)}
    raise UsageError(f"未知行程操作：{action}")


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", help="WhimNote 仓库路径（默认自动探测）")
    common.add_argument("--env-file", help="指定 .env 文件（默认使用仓库 .env）")
    common.add_argument("--base-url", help=f"WhimNote 服务地址（默认 {DEFAULT_BASE_URL}）")
    common.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help=f"等待图片分析/总结/导出的超时秒数（默认 {DEFAULT_TIMEOUT}）")

    parser = _JsonArgumentParser(
        prog="whimnote.py",
        description="WhimNote agent skill CLI (skill 0.4.0 for WhimNote 0.6+): personal assistant (today, inbox, tasks, reminders, calendar, recall, memory, trips, changes, agent turn) plus the original minutes workflow.",
    )
    parser.add_argument("--version", action="version", version=f"whimnote-minutes-skill {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("doctor", parents=[common], help="检查服务、仓库与模型配置（0.5.1+ 免口令）")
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
    p.add_argument("--continue-from", default=None, help="仅新建时可用：继承指定纪要的 checkpoint 要点作为新纪要背景（不能与 --session-id 同用）")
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

    p = sub.add_parser("import-url", parents=[common], help="剪藏一个网页链接：抓取正文并保存为一条记录（可加入进行中纪要/新建/随笔记）")
    p.add_argument("--url", required=True, help="http(s) 网页链接")
    p.add_argument("--title", default=None, help="与 --new 同用时是新纪要标题（缺省「链接剪藏：host」）；否则作为剪藏条目的标题/来源标题覆盖（可配合 --session-id 或自动路由）")
    p.add_argument("--session-id", default=None, help="追加到指定进行中纪要")
    p.add_argument("--new", action="store_true", help="新建纪要并导入该链接（已有 active 时需 --archive-current）")
    p.add_argument("--context", default=None, help="新建时的背景/主题")
    p.add_argument("--archive-current", action="store_true", help="新建前归档当前进行中的纪要（必须经用户明确同意）")
    p.add_argument("--continue-from", default=None, help="新建时继承指定纪要的 checkpoint 要点（不能与 --session-id 同用）")
    p.set_defaults(func=cmd_import_url)

    p = sub.add_parser("label", parents=[common], help="给消息设置标签（decision/action/evidence/key/question；空 labels 清空）")
    p.add_argument("--message-id", default=None, help="目标消息 ID")
    p.add_argument("--session-id", default=None, help="目标纪要 ID（与 --seq 一起定位消息）")
    p.add_argument("--seq", type=int, default=None, help="纪要内消息序号（从 1 开始；需配合 --session-id）")
    p.add_argument("--labels", nargs="?", const="", default=None, help="逗号分隔的标签，如 decision,key；清空用 --labels '' 或只写 --labels（兼容 PowerShell 丢弃空参数）；省略 --labels 报参数错误")
    p.set_defaults(func=cmd_label)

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

    p = sub.add_parser("backup", parents=[common], help="下载某场纪要的 JSONL 会话备份（可含附件 base64），不覆盖旧文件")
    p.add_argument("--session-id", required=True, help="纪要 ID")
    p.add_argument("--out", required=True, help="输出文件路径（*.jsonl）或目录；目录时使用服务端返回的文件名")
    p.add_argument("--no-files", action="store_true", help="不下载附件内容（include_files=0），备份更小")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("restore", parents=[common], help="从 JSONL 备份导入一场纪要（默认导入为归档会话）")
    p.add_argument("--file", required=True, help="JSONL 会话备份文件")
    p.add_argument("--activate", action="store_true", help="把导入的纪要设为进行中（若已有 active，需同时 --archive-current，否则返回 decision_required）")
    p.add_argument("--archive-current", action="store_true", help="与 --activate 同用：归档当前进行中纪要并激活导入的纪要（必须经用户明确同意）")
    p.set_defaults(func=cmd_restore)

    p = sub.add_parser("events", parents=[common], help="查看最近的 SSE 事件（追赶/调试用）")
    p.add_argument("--session-id", default=None, help="只查看该纪要的事件")
    p.add_argument("--after-id", type=int, default=None, help="只返回 id 大于该值的事件")
    p.add_argument("--limit", type=int, default=None, help="最多返回条数（1–500）")
    p.set_defaults(func=cmd_events)

    p = sub.add_parser("checkpoint", parents=[common], help="生成/确保某场纪要的 checkpoint（续会要点）")
    p.add_argument("--session-id", required=True, help="纪要 ID")
    p.add_argument("--force", action="store_true", help="强制重新生成 checkpoint")
    p.set_defaults(func=cmd_checkpoint)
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
    p.add_argument("--continue-from", default=None, help="新建监听时继承指定纪要的 checkpoint 要点（不能与 --session-id 同用；已有 active 仍需 --archive-current）")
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

    # ---- v0.4.0 个人助理命令 ----
    p = sub.add_parser("today", parents=[common], help="今日页：日程、到期/逾期、等待、待确认与简报")
    p.add_argument("--date", default=None, help="本地日期 YYYY-MM-DD（默认今天）")
    p.set_defaults(func=cmd_v06_today)

    p = sub.add_parser("inbox", parents=[common], help="收件箱：随手记、查看建议、保留或归档")
    p.add_argument("inbox_action", nargs="?", choices=["list", "add", "keep", "archive"], default="list")
    p.add_argument("--text", default=None, help="add 时的原文")
    p.add_argument("--message-id", default=None, help="keep/archive 时的消息 ID")
    p.add_argument("--state", default="new", choices=["new", "kept", "archived"], help="list 时的状态筛选")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_v06_inbox)

    p = sub.add_parser("tasks", parents=[common], help="任务与承诺：列表、新建、完成")
    p.add_argument("task_action", nargs="?", choices=["list", "create", "complete"], default="list")
    p.add_argument("--view", default="all", choices=["all", "today", "upcoming", "promise", "waiting", "done"])
    p.add_argument("--date-from", default=None); p.add_argument("--date-to", default=None)
    p.add_argument("--task-id", default=None, help="complete 时的任务 ID")
    p.add_argument("--title", default=None); p.add_argument("--detail", default=None)
    p.add_argument("--kind", default="task", choices=["task", "promise", "waiting"])
    p.add_argument("--priority", type=int, default=1, choices=[0, 1, 2])
    p.add_argument("--due-at", default=None); p.add_argument("--remind-at", default=None); p.add_argument("--counterparty", default=None)
    p.set_defaults(func=cmd_v06_tasks)

    p = sub.add_parser("reminders", parents=[common], help="提醒：列表、新建、延后、完成、忽略")
    p.add_argument("reminder_action", nargs="?", choices=["list", "create", "snooze", "done", "dismiss"], default="list")
    p.add_argument("--reminder-id", default=None); p.add_argument("--text", default=None); p.add_argument("--remind-at", default=None)
    p.add_argument("--recurrence", default=None); p.add_argument("--minutes", type=int, default=10); p.add_argument("--status", default=None)
    p.set_defaults(func=cmd_v06_reminders)

    p = sub.add_parser("calendar", parents=[common], help="本地日程：列表、新建（冲突提示）")
    p.add_argument("event_action", nargs="?", choices=["list", "create"], default="list")
    p.add_argument("--from", dest="from_ts", default=None); p.add_argument("--to", dest="to_ts", default=None)
    p.add_argument("--title", default=None); p.add_argument("--start-at", default=None); p.add_argument("--end-at", default=None)
    p.add_argument("--location", default=None); p.add_argument("--notes", default=None)
    p.set_defaults(func=cmd_v06_events)

    p = sub.add_parser("recall", parents=[common], help="带来源引用的回忆问答")
    p.add_argument("query", help="自然语言问题")
    p.add_argument("--types", default=None, help="逗号分隔的文档类型（message/summary/memory/agent/trip）")
    p.set_defaults(func=cmd_v06_recall)

    p = sub.add_parser("memory", parents=[common], help="长期记忆：列表、记住、忘记")
    p.add_argument("memory_action", nargs="?", choices=["list", "remember", "forget"], default="list")
    p.add_argument("--memory-id", default=None); p.add_argument("--content", default=None)
    p.add_argument("--kind", default="fact", choices=["fact", "preference"]); p.add_argument("--subject", default=None)
    p.add_argument("--status", default="active"); p.add_argument("--q", default=None); p.add_argument("--source-message-id", default=None)
    p.set_defaults(func=cmd_v06_memory)

    p = sub.add_parser("changes", parents=[common], help="统一变更集：列表、确认、拒绝、撤销")
    p.add_argument("change_action", nargs="?", choices=["list", "confirm", "reject", "undo"], default="list")
    p.add_argument("--change-id", default=None); p.add_argument("--status", default=None); p.add_argument("--origin", default=None)
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_v06_changes)

    p = sub.add_parser("agent", parents=[common], help="向唯一 Agent Core 发一句自然语言指令")
    p.add_argument("text", help="指令文本")
    p.add_argument("--thread-id", default=None, help="继续已有对话线程")
    p.set_defaults(func=cmd_v06_agent)

    p = sub.add_parser("trips", parents=[common], help="行程工作室：列表/新建/查看/对话/加入日历/撤销")
    p.add_argument("trip_action", nargs="?", choices=["list", "create", "get", "chat", "apply-to-calendar", "undo"], default="list")
    p.add_argument("--trip-id", default=None); p.add_argument("--title", default=None); p.add_argument("--brief", default=None, help="JSON 格式的 brief")
    p.add_argument("--destination", default=None); p.add_argument("--departure-city", default=None); p.add_argument("--start-date", default=None); p.add_argument("--days", type=int, default=None)
    p.add_argument("--message", default=None, help="chat 时的调整指令")
    p.set_defaults(func=cmd_v06_trips)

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

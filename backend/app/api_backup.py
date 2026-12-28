"""v0.6 助理数据 JSONL v2 备份 API（prefix /api）。

- GET  /api/backup/export -> JSONL 附件下载（application/x-ndjson；whimnote-backup-v2.jsonl）
- POST /api/backup/import -> 仅接受 JSON body：{"jsonl": "<JSONL 文本>", "mode": "skip"|"replace"}
  （不接受原始文本 body；也不支持 /api/backup/import 的原始 JSONL 直传）
  返回 backup_v2.import_backup() 的统计对象 {imported, skipped, total, ...}。

错误：
- 400：JSONL 内容/头部/版本/行格式/列/数据库约束校验失败（detail 带出错行号）
- 413：JSONL 字节数超过 IMPORT_MAX_MB，或数据行数超过 backup_v2.MAX_IMPORT_ROWS
- 422：请求体不是 JSON / 缺少 jsonl 字段（FastAPI + Pydantic 默认）
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from . import backup_v2
from .config import get_settings

logger = logging.getLogger("whimnote.api_backup")

router = APIRouter(prefix="/api")


class BackupImportRequest(BaseModel):
    """POST /api/backup/import 的 JSON body；未知字段忽略。"""

    model_config = ConfigDict(extra="ignore")

    jsonl: str
    mode: str | None = "skip"


@router.get("/backup/export")
def download_backup() -> Response:
    """下载 v0.6 新域 JSONL v2 备份（不含会话数据；会话仍用 session JSONL v1）。"""
    text = backup_v2.export_backup()
    headers = {
        "Content-Disposition": f'attachment; filename="{backup_v2.BACKUP_FILENAME}"',
        "Cache-Control": "no-store",
    }
    return Response(content=text, media_type=backup_v2.BACKUP_MEDIA_TYPE, headers=headers)


@router.post("/backup/import")
async def upload_backup(body: BackupImportRequest) -> dict[str, Any]:
    """导入 v0.6 新域 JSONL v2 备份（JSON body：jsonl + 可选 mode=skip|replace）。"""
    settings = get_settings()
    raw = body.jsonl
    size = len(raw.encode("utf-8"))
    max_bytes = int(float(settings.import_max_mb) * 1024 * 1024)
    if size > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"JSONL 备份超过 {settings.import_max_mb:g}MB 上限（当前 {size} 字节）",
        )
    mode = body.mode if body.mode is not None else "skip"
    try:
        return await asyncio.to_thread(backup_v2.import_backup, raw, mode)
    except backup_v2.BackupTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except backup_v2.BackupImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

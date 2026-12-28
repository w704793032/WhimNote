"""带引用的回忆：统一检索 -> 编号证据包 -> STRONG 模型归纳 -> 引用校验 / 证据片段 fallback。

- 无命中（或无有效证据）：found=False，不调 LLM。
- 有证据但 LLM 失败/未配置/返回不可用：直接列原文片段（带 [n]），不编造。
- 模型 answer 中的 [n] 只保留指向证据编号的引用，无效编号剔除；若没有任何有效引用则回退证据片段。
"""
from __future__ import annotations

import logging
import re
from typing import Any

from .. import llm as llm_module
from .. import prompts, timeutil
from ..config import get_settings
from . import index

logger = logging.getLogger("whimnote.memory.recall")

RECALL_PROMPT_VERSION = "recall-v1"
SEARCH_LIMIT = 20
EVIDENCE_CHAR_BUDGET = 12000
PER_EVIDENCE_CHARS = 3600

NO_EVIDENCE_ANSWER = "没有找到相关记录。可以换个关键词，或告诉我记在哪场记录里。"

_CITATION_RE = re.compile(r"\[(\d+(?:\s*[,，、;/]\s*\d+)*)\]")


async def chat_json(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """间接调用 llm.chat_json：允许测试 monkeypatch app.llm.chat_json 或本模块 chat_json。"""
    return await llm_module.chat_json(*args, **kwargs)


def _clip(text: Any, max_chars: int) -> str:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(value) <= max_chars:
        return value
    return value[:max_chars].rstrip() + "…"


def _evidence_date(created_at: Any) -> str:
    if created_at in (None, ""):
        return ""
    try:
        return timeutil.format_local(int(created_at), fmt="%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return ""


def _build_evidence(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把检索结果编号为 1..N 的证据，并控制总字数约 <= 12000。"""
    evidence: list[dict[str, Any]] = []
    used_chars = 0
    for result in results:
        text = str(result.get("text") or "").strip()
        if not text:
            text = str(result.get("snippet") or "").strip()
        if not text:
            text = str(result.get("title") or "").strip()
        if not text:
            continue
        number = len(evidence) + 1
        title = _clip(result.get("title") or "未命名记录", 80)
        date_text = _evidence_date(result.get("created_at"))
        header = f"[{number}] {result.get('doc_type', '')}｜{title}｜{date_text}"
        remaining = EVIDENCE_CHAR_BUDGET - used_chars - len(header) - 2
        if remaining < 160:
            if evidence:
                break
            remaining = 160
        limit = min(PER_EVIDENCE_CHARS, remaining)
        excerpt = text[:limit].rstrip()
        if len(text) > len(excerpt):
            excerpt += "…"
        evidence.append(
            {
                "index": number,
                "doc_type": result.get("doc_type", ""),
                "doc_id": result.get("doc_id", ""),
                "title": result.get("title") or "",
                "text": excerpt,
                "quote": result.get("snippet") or _clip(text, 200),
                "created_at": result.get("created_at"),
                "session_id": result.get("session_id"),
                "source_refs": result.get("source_refs") or [],
                "score": result.get("score"),
            }
        )
        used_chars += len(header) + len(excerpt) + 2
    return evidence


def _citations(evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "index": item["index"],
            "doc_type": item["doc_type"],
            "doc_id": item["doc_id"],
            "title": item["title"],
            "quote": item["quote"],
            "source_refs": item["source_refs"],
            "score": item["score"],
            "session_id": item["session_id"],
            "created_at": item["created_at"],
        }
        for item in evidence
    ]


def _fallback_answer(evidence: list[dict[str, Any]]) -> str:
    lines = ["以下是找到的相关记录（未能生成带引用的归纳，直接列出原文片段）："]
    for item in evidence:
        snippet = _clip(item.get("quote") or item.get("text") or "", 200)
        title = _clip(item.get("title") or "未命名记录", 60)
        lines.append(f"[{item['index']}] 《{title}》：{snippet}")
    return "\n".join(lines)


def _sanitize_answer(answer: str, valid_indices: set[int]) -> tuple[str, set[int]]:
    """只保留指向有效证据的 [n]；无有效引用的标记整体删除。"""
    used: set[int] = set()

    def replace_match(match: re.Match[str]) -> str:
        numbers = [int(part) for part in re.findall(r"\d+", match.group(1))]
        good: list[int] = []
        for number in numbers:
            if number in valid_indices and number not in good:
                good.append(number)
                used.add(number)
        if not good:
            return ""
        return "".join(f"[{number}]" for number in good)

    cleaned = _CITATION_RE.sub(replace_match, str(answer or ""))
    cleaned = cleaned.strip()
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.strip(), used


def _no_evidence(query: str) -> dict[str, Any]:
    return {
        "query": query,
        "answer": NO_EVIDENCE_ANSWER,
        "found": False,
        "citations": [],
        "evidence_count": 0,
    }


async def answer(
    query: str,
    *,
    types: Any = None,
    date_from: Any = None,
    date_to: Any = None,
) -> dict[str, Any]:
    """回忆问答：检索证据 -> 真实证据才调 LLM -> 引用校验 / fallback。"""
    query_text = str(query or "").strip()
    if not query_text:
        return _no_evidence(query_text)

    results = index.search(
        query_text,
        types=types,
        date_from=date_from,
        date_to=date_to,
        limit=SEARCH_LIMIT,
    )
    if not results:
        return _no_evidence(query_text)

    evidence = _build_evidence(results)
    if not evidence:
        return _no_evidence(query_text)

    valid_indices = {item["index"] for item in evidence}
    citations = _citations(evidence)
    answer_text: str | None = None

    settings = get_settings()
    payload = {
        "question": query_text,
        "today": timeutil.local_date(),
        "timezone": settings.timezone,
        "evidence": [
            {
                "index": item["index"],
                "doc_type": item["doc_type"],
                "title": item["title"],
                "date": _evidence_date(item.get("created_at")),
                "text": item["text"],
            }
            for item in evidence
        ],
    }
    try:
        system_prompt = prompts.load_prompt("recall_system")
        result = await chat_json(
            "recall_answer",
            system_prompt,
            payload,
            tier="strong",
            prompt_version=RECALL_PROMPT_VERSION,
        )
    except Exception as exc:  # noqa: BLE001 - 模型不可用/失败时回退证据片段，不编造
        logger.warning("回忆调用 LLM 失败，使用证据片段 fallback：%s", exc)
        result = None

    if isinstance(result, dict):
        raw_answer = result.get("answer")
        if isinstance(raw_answer, str) and raw_answer.strip():
            cleaned, used = _sanitize_answer(raw_answer, valid_indices)
            if cleaned and used:
                answer_text = cleaned

    if answer_text is None:
        answer_text = _fallback_answer(evidence)

    return {
        "query": query_text,
        "answer": answer_text,
        "found": True,
        "citations": citations,
        "evidence_count": len(evidence),
    }

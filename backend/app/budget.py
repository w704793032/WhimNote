"""Token 预算：轻量估算（不引入 tiktoken），用于总结分段/归并与诊断。

经验值：中文每字约 1 token，ASCII 每 4 字符约 1 token；结果偏保守，宁可多分段，避免超模型上下文。"""

import json
import math
import re
from typing import Any

_CJK_RE = re.compile(r"[\u2e80-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af\uff00-\uffef]" )
_BREAK_CHARS = "\n。！？；.!?;：:，,"


def count_cjk(text: str) -> int:
    return len(_CJK_RE.findall(text))


def estimate_tokens(value: Any) -> int:
    """估算一段文本/JSON 的 token 数（含约 8 token 固定开销）。"""
    if value is None:
        return 0
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if not text:
        return 0
    cjk = count_cjk(text)
    other = len(text) - cjk
    return max(1, int(math.ceil(cjk * 1.0 + other / 4.0 + 8)))


def estimate_payload_tokens(system: str, payload: Any) -> int:
    return estimate_tokens(system) + estimate_tokens(payload)


def _chunk_text(text: str, max_tokens: int) -> list[str]:
    """按估算 token 切分长文本，优先在换行/句末标点处断开；不丢文字。"""
    text = text or ""
    if not text.strip():
        return []
    budget = max(80, int(max_tokens))
    chunks: list[str] = []
    buf: list[str] = []
    current = 0.0
    last_break = -1
    for ch in text:
        weight = 1.0 if _CJK_RE.match(ch) else 0.28
        buf.append(ch)
        current += weight
        if ch in _BREAK_CHARS:
            last_break = len(buf)
        if current >= budget - 2:
            cut = last_break if last_break >= max(1, len(buf) // 3) else len(buf)
            piece = "".join(buf[:cut]).strip()
            if piece:
                chunks.append(piece)
            rest = buf[cut:]
            buf = rest
            current = sum(1.0 if _CJK_RE.match(c) else 0.28 for c in rest)
            last_break = -1
            for idx, c in enumerate(rest):
                if c in _BREAK_CHARS:
                    last_break = idx + 1
    tail = "".join(buf).strip()
    if tail:
        chunks.append(tail)
    return chunks


def _split_message_payload(payload: dict[str, Any], max_tokens: int) -> list[dict[str, Any]]:
    """单条消息超过预算（长文/长附件）时，按内容顺序拆成多个片段，保留 seq/labels/来源。"""
    budget = max(200, int(max_tokens) - 90)
    blocks: list[str] = []
    text = str(payload.get("text") or "").strip()
    if text:
        blocks.append(text)
    for attachment in payload.get("attachments") or []:
        att_text = str(attachment.get("text") or "").strip()
        if att_text:
            name = attachment.get("name") or attachment.get("filename") or "附件"
            blocks.append(f"[附件 {name}]\n{att_text}")
    if not blocks:
        return [dict(payload)]
    pieces: list[str] = []
    for block in blocks:
        if estimate_tokens(block) <= budget:
            pieces.append(block)
        else:
            pieces.extend(_chunk_text(block, budget))
    # 顺序合并小片段，避免每个附件单独占一段
    merged: list[str] = []
    current = ""
    for piece in pieces:
        candidate = (current + "\n\n" + piece) if current else piece
        if current and estimate_tokens(candidate) > budget:
            merged.append(current)
            current = piece
        else:
            current = candidate
    if current:
        merged.append(current)
    meta_attachments = [
        {
            "name": att.get("name"),
            "mime": att.get("mime"),
            "role": att.get("role"),
            "parse_status": att.get("parse_status"),
            "caption": att.get("caption"),
        }
        for att in (payload.get("attachments") or [])
    ]
    total = len(merged) or 1
    result: list[dict[str, Any]] = []
    for index, part_text in enumerate(merged or [""]):
        item = dict(payload)
        item["text"] = part_text
        item["attachments"] = meta_attachments
        item["part"] = f"{index + 1}/{total}"
        result.append(item)
    return result


def plan_message_groups(
    messages: list[dict[str, Any]],
    *,
    max_tokens: int,
    overhead_tokens: int = 0,
) -> list[list[dict[str, Any]]]:
    """把消息 payload 按 token 预算分组；超长消息自动拆 part 后再分组。"""
    budget = max(600, int(max_tokens) - int(overhead_tokens))
    expanded: list[dict[str, Any]] = []
    for message in messages:
        if estimate_tokens(message) > budget:
            expanded.extend(_split_message_payload(message, budget))
        else:
            expanded.append(message)
    groups: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    current_tokens = 0
    for message in expanded:
        cost = estimate_tokens(message)
        if current and current_tokens + cost > budget:
            groups.append(current)
            current = []
            current_tokens = 0
        current.append(message)
        current_tokens += cost
    if current:
        groups.append(current)
    return groups or [[]]


def plan_summary_groups(
    summaries: list[dict[str, Any]],
    *,
    max_tokens: int,
    overhead_tokens: int = 0,
    min_groups: int = 1,
) -> list[list[dict[str, Any]]]:
    """把段摘要按预算分组用于下一层归并；尽量把数量压下来（每组至少 2 个，除非只剩 1 个）。"""
    budget = max(800, int(max_tokens) - int(overhead_tokens))
    if not summaries:
        return []
    items = [{"summary": item} for item in summaries]
    groups: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    current_tokens = 0
    for item in items:
        cost = estimate_tokens(item)
        if current and current_tokens + cost > budget:
            groups.append(current)
            current = []
            current_tokens = 0
        current.append(item)
        current_tokens += cost
    if current:
        groups.append(current)
    # 避免出现大量仅含 1 个元素的小组：并入相邻组，保证每轮归并都能把数量压下来。
    if len(groups) > 1:
        if all(len(group) == 1 for group in groups):
            paired: list[list[dict[str, Any]]] = []
            for i in range(0, len(groups), 2):
                pair = list(groups[i])
                if i + 1 < len(groups):
                    pair.extend(groups[i + 1])
                paired.append(pair)
            if len(paired) > 1 and len(paired[-1]) == 1:
                paired[-2].extend(paired.pop())
            groups = paired
        else:
            merged: list[list[dict[str, Any]]] = []
            carry: list[dict[str, Any]] = []
            for group in groups:
                if len(group) == 1:
                    if merged:
                        merged[-1].extend(group)
                    else:
                        carry.extend(group)
                    continue
                if carry:
                    group = carry + group
                    carry = []
                merged.append(group)
            if carry:
                if merged:
                    merged[-1].extend(carry)
                else:
                    merged.append(carry)
            groups = merged
    return groups
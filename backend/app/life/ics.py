"""最小 RFC5545 ICS 生成：UTC Z 时间、UID=<event id>@whimnote、SUMMARY/LOCATION/DESCRIPTION。"""
from __future__ import annotations

from datetime import datetime, timezone as dt_timezone
from typing import Any


def _utc_stamp(ts: int | float) -> str:
    return datetime.fromtimestamp(int(ts), tz=dt_timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def escape_text(value: Any) -> str:
    """RFC 5545 TEXT 转义：反斜杠、换行、分号、逗号。"""
    text = str(value or "")
    text = text.replace("\\", "\\\\")
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")
    text = text.replace(";", "\\;").replace(",", "\\,")
    return text


def fold_line(line: str, limit: int = 75) -> list[str]:
    """按 UTF-8 字节折叠到 <=75 octets（续行以空格开头，首字符不拆分）。"""
    data = line.encode("utf-8")
    if len(data) <= limit:
        return [line]
    chunks: list[str] = []
    start = 0
    first = True
    while start < len(data):
        budget = limit if first else limit - 1  # 续行前缀空格占 1 octet
        end = min(start + budget, len(data))
        while end < len(data) and end > start and (data[end] & 0xC0) == 0x80:
            end -= 1
        chunks.append(data[start:end].decode("utf-8"))
        start = end
        first = False
    return [chunks[0]] + [" " + chunk for chunk in chunks[1:]]


def build_ics(events: list[dict[str, Any]]) -> str:
    lines: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//WhimNote//WhimNote v0.6//CN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:WhimNote",
    ]
    for event in events:
        lines.append("BEGIN:VEVENT")
        lines.append(f"UID:{event['id']}@whimnote")
        lines.append(f"DTSTAMP:{_utc_stamp(event['updated_at'])}")
        lines.append(f"CREATED:{_utc_stamp(event['created_at'])}")
        lines.append(f"LAST-MODIFIED:{_utc_stamp(event['updated_at'])}")
        lines.append(f"DTSTART:{_utc_stamp(event['start_at'])}")
        lines.append(f"DTEND:{_utc_stamp(event['end_at'])}")
        lines.append(f"SUMMARY:{escape_text(event['title'])}")
        if event.get("location"):
            lines.append(f"LOCATION:{escape_text(event['location'])}")
        if event.get("notes"):
            lines.append(f"DESCRIPTION:{escape_text(event['notes'])}")
        if event.get("all_day"):
            lines.append("X-WHIMNOTE-ALL-DAY:TRUE")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    folded: list[str] = []
    for line in lines:
        folded.extend(fold_line(line))
    return "\r\n".join(folded) + "\r\n"

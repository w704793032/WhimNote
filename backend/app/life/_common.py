"""life 域共享的 JSON/字段校验与时间窗小工具（不访问业务表）。"""
from __future__ import annotations

import json
import re
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..timeutil import date_key_to_date, day_bounds, to_epoch

OWNER_ID = "local"

_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def loads(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (list, dict)):
        return value
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def refs(value: Any, field: str = "source_refs") -> list[Any]:
    """source_refs 始终以 list 形式落库/返回；容忍 JSON 字符串与单个 dict。"""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise ValueError(f"{field} 必须是数组") from exc
    if isinstance(value, dict):
        return [dict(value)]
    if isinstance(value, (list, tuple)):
        return list(value)
    raise ValueError(f"{field} 必须是数组")


def clean_title(value: Any, field: str = "标题") -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field}不能为空")
    text = value.strip()
    if not text:
        raise ValueError(f"{field}不能为空")
    return text


def clean_text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value
    return str(value)


def clean_choice(value: Any, allowed: tuple[str, ...], field: str, *, default: str | None = None) -> str:
    if value is None or value == "":
        if default is not None:
            return default
        raise ValueError(f"{field}不能为空")
    text = str(value).strip()
    if text not in allowed:
        raise ValueError(f"{field} 不支持：{text}（可选：{'/'.join(allowed)}）")
    return text


def clean_priority(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("priority 必须是 0..2 的整数")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("priority 必须是 0..2 的整数") from exc
    if number < 0 or number > 2:
        raise ValueError("priority 必须是 0..2 的整数")
    return number


def clean_int(value: Any, field: str, *, minimum: int | None = None, maximum: int | None = None) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field}必须是整数")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field}必须是整数") from exc
    if minimum is not None and number < minimum:
        raise ValueError(f"{field} 不能小于 {minimum}")
    if maximum is not None and number > maximum:
        raise ValueError(f"{field} 不能大于 {maximum}")
    return number


def to_bool(value: Any, field: str = "all_day") -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
    raise ValueError(f"{field} 必须是布尔值")


def clean_channels(value: Any) -> list[str]:
    """channels ∈ {in_app,browser,email}；缺省/空 → ['in_app']，去重保序。"""
    if value is None or value == "":
        return ["in_app"]
    if isinstance(value, str):
        raw_list = [part.strip() for part in value.replace(";", ",").split(",") if part.strip()]
    elif isinstance(value, (list, tuple)):
        raw_list = [str(part).strip() for part in value if str(part).strip()]
    else:
        raise ValueError("channels 必须是数组")
    allowed = ("in_app", "browser", "email")
    out: list[str] = []
    for item in raw_list:
        if item not in allowed:
            raise ValueError(f"channels 不支持：{item}（可选：in_app/browser/email）")
        if item not in out:
            out.append(item)
    return out or ["in_app"]


def clean_timezone(value: Any, default: str) -> str:
    """显式时区必须是合法 IANA 名（或默认中国时区的固定偏移回退）；缺省用配置时区。"""
    if value is None or str(value).strip() == "":
        return default
    text = str(value).strip()
    try:
        ZoneInfo(text)
        return text
    except (ZoneInfoNotFoundError, ValueError):
        if text in ("Asia/Shanghai", "Asia/Chongqing", "Asia/Hong_Kong", "Asia/Taipei", "PRC"):
            return text
        raise ValueError(f"timezone 不支持：{text}")


def parse_date_key(value: Any, *, default: str | None = None) -> str:
    if value is None or value == "":
        if default is not None:
            return default
        raise ValueError("日期不能为空")
    text = str(value).strip()
    try:
        date_key_to_date(text)
    except ValueError as exc:
        raise ValueError("日期格式必须为 YYYY-MM-DD") from exc
    return text


def date_bound(value: Any, *, end: bool = False, tz: str | None = None) -> int | None:
    """任务列表的 due_at 范围边界。date-only 视为整天（date_to 含当天）；其他走 to_epoch。"""
    if value is None or value == "":
        return None
    text = str(value).strip() if isinstance(value, str) else value
    if isinstance(text, str) and _DATE_ONLY.match(text):
        start, next_start = day_bounds(text, tz=tz)
        return next_start - 1 if end else start
    ts = to_epoch(text, tz=tz)
    return int(ts) if ts is not None else None


def window_start(value: Any, *, tz: str | None = None) -> int | None:
    """日历 from 参数：date-only 取当地 00:00。"""
    if value is None or value == "":
        return None
    text = str(value).strip() if isinstance(value, str) else value
    if isinstance(text, str) and _DATE_ONLY.match(text):
        return day_bounds(text, tz=tz)[0]
    ts = to_epoch(text, tz=tz)
    return int(ts) if ts is not None else None


def window_end(value: Any, *, tz: str | None = None) -> int | None:
    """日历 to 参数（排他上界）：date-only 取次日 00:00。"""
    if value is None or value == "":
        return None
    text = str(value).strip() if isinstance(value, str) else value
    if isinstance(text, str) and _DATE_ONLY.match(text):
        return day_bounds(text, tz=tz)[1]
    ts = to_epoch(text, tz=tz)
    return int(ts) if ts is not None else None


def row_dict(row: Any) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}

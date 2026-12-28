"""v0.6 时间工具：统一 UTC epoch 秒与 Asia/Shanghai 本地日期/时间窗的换算。

所有业务表的时间列均为 UTC epoch 秒（整数）；start_date / date_key 为本地 YYYY-MM-DD。
API 可接受 epoch 秒或 ISO 字符串；输出统一 epoch 秒，另由前端格式化。
"""
from __future__ import annotations

from datetime import date, datetime, time as dt_time, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import get_settings


def get_tz(name: str | None = None):
    """Prefers IANA tzdata; falls back to fixed +08:00 for the default China zones if tzdata is not installed."""
    key = name or get_settings().timezone or "Asia/Shanghai"
    try:
        return ZoneInfo(key)
    except (ZoneInfoNotFoundError, KeyError):
        if key in ("Asia/Shanghai", "Asia/Chongqing", "Asia/Hong_Kong", "Asia/Taipei", "PRC"):
            return dt_timezone(timedelta(hours=8))
        return dt_timezone.utc


def to_epoch(value: object, *, tz: str | None = None) -> int | None:
    """把 None/空串/int/float/ISO 字符串/date/datetime 转成 UTC epoch 秒。

    无时区的 ISO 字符串按本地时区解释；带 Z 或 +08:00 的按对应时刻。
    """
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("时间不能是布尔值")
    if isinstance(value, (int, float)):
        return int(value)
    zone = get_tz(tz)
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=zone)
        return int(dt.timestamp())
    if isinstance(value, date):
        dt = datetime(value.year, value.month, value.day, tzinfo=zone)
        return int(dt.timestamp())
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if raw.lstrip("-").isdigit():
            return int(raw)
        iso = raw.replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(iso)
        except ValueError as exc:
            raise ValueError(f"无法解析时间：{value}") from exc
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=zone)
        return int(dt.timestamp())
    raise ValueError(f"无法解析时间：{value!r}")


def iso_local(epoch: int | float | None, *, tz: str | None = None) -> str | None:
    """epoch → ISO 8601 本地时间（带偏移），便于回显绝对时间。"""
    if epoch is None:
        return None
    return datetime.fromtimestamp(int(epoch), get_tz(tz)).isoformat(timespec="seconds")


def local_date(epoch: int | float | None = None, *, tz: str | None = None) -> str:
    """epoch → 本地 YYYY-MM-DD；默认当前时刻。"""
    ts = int(epoch) if epoch is not None else int(datetime.now(dt_timezone.utc).timestamp())
    return datetime.fromtimestamp(ts, get_tz(tz)).date().isoformat()


def date_key_to_date(date_key: str) -> date:
    return datetime.strptime(date_key, "%Y-%m-%d").date()


def day_bounds(date_key: str | None = None, *, tz: str | None = None) -> tuple[int, int]:
    """本地日期 → [00:00, 次日 00:00) 的 UTC epoch 边界。"""
    zone = get_tz(tz)
    d = date_key_to_date(date_key) if date_key else datetime.now(zone).date()
    start = datetime(d.year, d.month, d.day, tzinfo=zone)
    end = start + timedelta(days=1)
    return int(start.timestamp()), int(end.timestamp())


def combine_local(date_key: str, hhmm: str, *, tz: str | None = None) -> int:
    """本地日期 + HH:MM → UTC epoch。"""
    d = date_key_to_date(date_key)
    hh, mm = (hhmm.strip().split(":") + ["0"])[:2]
    zone = get_tz(tz)
    return int(datetime(d.year, d.month, d.day, int(hh), int(mm), tzinfo=zone).timestamp())


def format_local(epoch: int | float | None, *, tz: str | None = None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    if epoch is None:
        return ""
    return datetime.fromtimestamp(int(epoch), get_tz(tz)).strftime(fmt)


def add_days(date_key: str, days: int) -> str:
    return (date_key_to_date(date_key) + timedelta(days=days)).isoformat()


def week_bounds(date_key: str | None = None, *, tz: str | None = None) -> tuple[str, str]:
    """本周一 00:00 到下周一的本地日期键（周一为一周开始）。"""
    zone = get_tz(tz)
    d = date_key_to_date(date_key) if date_key else datetime.now(zone).date()
    monday = d - timedelta(days=d.weekday())
    return monday.isoformat(), (monday + timedelta(days=7)).isoformat()


def parse_hhmm(value: object, default: str = "09:00") -> str:
    raw = str(value or "").strip()
    if not raw:
        return default
    try:
        hh, mm = raw.split(":")[:2]
        h, m = int(hh), int(mm)
        if not (0 <= h <= 23 and 0 <= m <= 59):
            return default
        return f"{h:02d}:{m:02d}"
    except Exception:
        return default

"""受限 RRULE 子集：FREQ=DAILY|WEEKLY|MONTHLY;INTERVAL;COUNT;UNTIL;BYDAY(仅 WEEKLY)。

- anchor = reminder.remind_at（显式首次提醒时刻），始终作为第 0 个 occurrence；
- 后续 occurrence 按本地时区的墙上时间递推（跨 DST 保持本地钟点）；
- 解析失败抛 ValueError（服务层转 422）。
"""
from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone as dt_timezone
from typing import Any, Iterator

from ..timeutil import day_bounds, get_tz, to_epoch

WEEKDAY_CODES = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
_RRULE_DATE = re.compile(r"^\d{8}$")
_RRULE_DT_Z = re.compile(r"^\d{8}T\d{6}Z$")
_RRULE_DT = re.compile(r"^\d{8}T\d{6}$")
_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ALLOWED_KEYS = {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY"}


@dataclass(frozen=True)
class RecurrenceRule:
    freq: str
    interval: int = 1
    count: int | None = None
    until: int | None = None
    byday: tuple[int, ...] = ()
    raw: str = ""


def _parse_until(raw: str, *, tz: str | None = None) -> int:
    text = raw.strip()
    if not text:
        raise ValueError("UNTIL 不能为空")
    if _RRULE_DT_Z.match(text):
        dt = datetime.strptime(text, "%Y%m%dT%H%M%SZ").replace(tzinfo=dt_timezone.utc)
        return int(dt.timestamp())
    if _RRULE_DT.match(text):
        dt = datetime.strptime(text, "%Y%m%dT%H%M%S")
        return int(to_epoch(dt, tz=tz))
    if _RRULE_DATE.match(text) or _DATE_ONLY.match(text):
        d = datetime.strptime(text if len(text) == 8 else text.replace("-", ""), "%Y%m%d").date()
        return day_bounds(d.isoformat(), tz=tz)[1] - 1
    if text.lstrip("-").isdigit():
        return int(text)
    return int(to_epoch(text, tz=tz))


def parse_rule(raw: Any, *, tz: str | None = None) -> RecurrenceRule | None:
    """解析并校验受限 RRULE；空值 → None。"""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("recurrence_rule 必须是字符串")
    original = raw.strip()
    if not original:
        return None
    text = original
    if text.upper().startswith("RRULE:"):
        text = text[6:].strip()
    parts = [part.strip() for part in text.split(";") if part.strip()]
    if not parts:
        raise ValueError("重复规则不能为空")
    values: dict[str, str] = {}
    for part in parts:
        if "=" not in part:
            raise ValueError(f"重复规则格式错误：{part}")
        key, value = part.split("=", 1)
        key = key.strip().upper()
        value = value.strip()
        if key in values:
            raise ValueError(f"重复规则字段重复：{key}")
        values[key] = value
    unknown = sorted(set(values) - _ALLOWED_KEYS)
    if unknown:
        raise ValueError(f"不支持的重复规则字段：{', '.join(unknown)}")
    freq = values.get("FREQ", "").upper()
    if freq not in ("DAILY", "WEEKLY", "MONTHLY"):
        raise ValueError("重复规则 FREQ 仅支持 DAILY/WEEKLY/MONTHLY")
    interval = 1
    if "INTERVAL" in values:
        try:
            interval = int(values["INTERVAL"])
        except ValueError as exc:
            raise ValueError("INTERVAL 必须是正整数") from exc
        if interval < 1 or interval > 1000:
            raise ValueError("INTERVAL 必须在 1 到 1000 之间")
    count = None
    if "COUNT" in values:
        try:
            count = int(values["COUNT"])
        except ValueError as exc:
            raise ValueError("COUNT 必须是正整数") from exc
        if count < 1:
            raise ValueError("COUNT 必须 >= 1")
    until = None
    if "UNTIL" in values:
        try:
            until = _parse_until(values["UNTIL"], tz=tz)
        except ValueError as exc:
            raise ValueError(f"UNTIL 无法解析：{values['UNTIL']}") from exc
    byday: list[int] = []
    if "BYDAY" in values:
        if freq != "WEEKLY":
            raise ValueError("BYDAY 仅支持 FREQ=WEEKLY")
        for item in values["BYDAY"].split(","):
            code = item.strip().upper()
            if code not in WEEKDAY_CODES:
                raise ValueError(f"BYDAY 不支持：{item.strip() or '(空)'}")
            day = WEEKDAY_CODES[code]
            if day not in byday:
                byday.append(day)
        if not byday:
            raise ValueError("BYDAY 不能为空")
        byday.sort()
    return RecurrenceRule(
        freq=freq,
        interval=interval,
        count=count,
        until=until,
        byday=tuple(byday),
        raw=original,
    )


def _anchor_local(anchor: int, tz: str | None) -> datetime:
    return datetime.fromtimestamp(int(anchor), get_tz(tz))


def _combine_local(day: date, ref: datetime, tz: str | None) -> int:
    dt = datetime(
        day.year, day.month, day.day,
        ref.hour, ref.minute, ref.second, ref.microsecond,
        tzinfo=get_tz(tz),
    )
    return int(dt.timestamp())


def _slot_at(anchor: int, rule: RecurrenceRule, index: int, tz: str | None) -> int | None:
    """无 BYDAY 规则的第 index 个 occurrence（0-based）；年份越界返回 None。"""
    if index == 0:
        return int(anchor)
    ad = _anchor_local(anchor, tz)
    if rule.freq == "DAILY":
        day: date | None = ad.date() + timedelta(days=index * rule.interval)
    elif rule.freq == "WEEKLY":
        day = ad.date() + timedelta(days=index * rule.interval * 7)
    else:
        total = ad.year * 12 + (ad.month - 1) + index * rule.interval
        year, month0 = divmod(total, 12)
        month = month0 + 1
        if year < 1 or year > 9999:
            return None
        day = date(year, month, min(ad.day, monthrange(year, month)[1]))
    return _combine_local(day, ad, tz)


def _iter_indexed(anchor: int, rule: RecurrenceRule, *, tz: str | None, cap: int = 20000) -> Iterator[tuple[int, int]]:
    """按 index 产出 (i, epoch)；受 COUNT/UNTIL/cap 限制。"""
    ad = _anchor_local(anchor, tz)
    if not rule.byday:
        i = 0
        while i < cap:
            ts = _slot_at(anchor, rule, i, tz)
            if ts is None:
                return
            if i > 0 and rule.until is not None and ts > rule.until:
                return
            yield i, ts
            if rule.count is not None and i + 1 >= rule.count:
                return
            i += 1
        return
    # WEEKLY + BYDAY
    yield 0, int(anchor)
    idx = 1
    if (rule.count is not None and idx >= rule.count) or idx >= cap:
        return
    anchor_monday = ad.date() - timedelta(days=ad.weekday())
    step = max(1, rule.interval)
    for week in range(0, cap + 1):
        monday = anchor_monday + timedelta(weeks=week * step)
        for wd in rule.byday:
            day = monday + timedelta(days=wd)
            ts = _combine_local(day, ad, tz)
            if ts <= anchor:
                continue
            if rule.until is not None and ts > rule.until:
                return
            yield idx, ts
            idx += 1
            if rule.count is not None and idx >= rule.count:
                return
            if idx >= cap:
                return


def _find_index(anchor: int, rule: RecurrenceRule, occurrence: int, tz: str | None) -> int | None:
    if occurrence == anchor:
        return 0
    if not rule.byday:
        ad = _anchor_local(anchor, tz)
        od = _anchor_local(occurrence, tz)
        diff_days = (od.date() - ad.date()).days
        k: int | None = None
        if rule.freq == "DAILY":
            if diff_days > 0 and diff_days % rule.interval == 0:
                k = diff_days // rule.interval
        elif rule.freq == "WEEKLY":
            step_days = 7 * rule.interval
            if diff_days > 0 and diff_days % step_days == 0:
                k = diff_days // step_days
        else:
            months = (od.year - ad.year) * 12 + (od.month - ad.month)
            if months > 0 and months % rule.interval == 0:
                k = months // rule.interval
        if k is None:
            return None
        if rule.count is not None and k >= rule.count:
            return None
        if rule.until is not None and occurrence > rule.until:
            return None
        if _slot_at(anchor, rule, k, tz) == occurrence:
            return k
        return None
    for i, ts in _iter_indexed(anchor, rule, tz=tz, cap=20000):
        if ts == occurrence:
            return i
        if ts > occurrence:
            return None
    return None


def _next_simple(anchor: int, rule: RecurrenceRule, start: int, tz: str | None, now_ts: int) -> int | None:
    ad = _anchor_local(anchor, tz)
    nd = _anchor_local(now_ts, tz)
    if rule.freq == "DAILY":
        approx = max(0, (nd.date() - ad.date()).days // rule.interval)
    elif rule.freq == "WEEKLY":
        approx = max(0, (nd.date() - ad.date()).days // (7 * rule.interval))
    else:
        months = (nd.year - ad.year) * 12 + (nd.month - ad.month)
        approx = max(0, months // rule.interval)
    k = max(start, approx)
    for _ in range(8):
        if rule.count is not None and k >= rule.count:
            return None
        ts = _slot_at(anchor, rule, k, tz)
        if ts is None:
            return None
        if rule.until is not None and ts > rule.until:
            return None
        if ts > now_ts:
            return ts
        k += 1
    return None


def next_occurrence(
    anchor: int,
    rule: RecurrenceRule | None,
    *,
    tz: str | None = None,
    now_ts: int,
    fired_occurrence: int,
    fired_count: int = 1,
) -> int | None:
    """计算本次触发后的下一个 occurrence（> now_ts，跳过补扫期间错过的槽位）；无则 None。

    fired_count：含本次在内的已投递 occurrence 数（用于 snooze 后偏离原序列时定位 COUNT）。
    """
    if rule is None:
        return None
    seq_idx = _find_index(anchor, rule, fired_occurrence, tz)
    start = seq_idx + 1 if seq_idx is not None else max(1, int(fired_count or 0))
    if rule.count is not None and start >= rule.count:
        return None
    if not rule.byday:
        return _next_simple(anchor, rule, start, tz, now_ts)
    for i, ts in _iter_indexed(anchor, rule, tz=tz, cap=20000):
        if i < start:
            continue
        if ts > now_ts:
            return ts
    return None

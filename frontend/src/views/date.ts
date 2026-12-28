// v0.6：本地时区日期/时间工具（表单与列表共用；只做展示与 input 值转换，不做业务校验）。

const pad2 = (value: number): string => String(value).padStart(2, '0');

export function dateKeyOfDate(date: Date): string {
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
}

export function dateKeyFromEpoch(epoch?: number | null): string {
  if (typeof epoch !== 'number' || !Number.isFinite(epoch) || epoch <= 0) return '';
  return dateKeyOfDate(new Date(epoch * 1000));
}

export function todayDateKey(): string {
  return dateKeyOfDate(new Date());
}

export function isValidDateKey(key: string | null | undefined): key is string {
  return typeof key === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(key);
}

/** 把 YYYY-MM-DD 解析为本地时区当天 00:00 的 Date；非法返回 null。 */
export function parseDateKey(key: string | null | undefined): Date | null {
  if (!isValidDateKey(key)) return null;
  const [year, month, day] = key.split('-').map((part) => Number(part));
  const date = new Date(year, month - 1, day);
  if (Number.isNaN(date.getTime())) return null;
  if (date.getFullYear() !== year || date.getMonth() !== month - 1 || date.getDate() !== day) return null;
  return date;
}

export function addDaysToKey(key: string, days: number): string {
  const date = parseDateKey(key) ?? new Date();
  const next = new Date(date.getFullYear(), date.getMonth(), date.getDate() + days);
  return dateKeyOfDate(next);
}

/** 以周一为一周的开始，返回该日期所在周的周一。 */
export function startOfWeekKey(key?: string | null): string {
  const date = parseDateKey(key) ?? new Date();
  const offset = (date.getDay() + 6) % 7; // 周一=0
  return addDaysToKey(dateKeyOfDate(date), -offset);
}

export function weekDateKeys(anchorKey?: string | null): string[] {
  const start = startOfWeekKey(anchorKey);
  return Array.from({ length: 7 }, (_, index) => addDaysToKey(start, index));
}

export function startOfDayEpoch(key: string): number | null {
  const date = parseDateKey(key);
  return date ? Math.floor(date.getTime() / 1000) : null;
}

export function endOfDayEpoch(key: string): number | null {
  const start = startOfDayEpoch(key);
  return start === null ? null : start + 86_400;
}

/** datetime-local 输入值（YYYY-MM-DDTHH:mm，本地时区）。 */
export function toDatetimeInput(epoch?: number | null): string {
  if (typeof epoch !== 'number' || !Number.isFinite(epoch) || epoch <= 0) return '';
  const date = new Date(epoch * 1000);
  return `${dateKeyOfDate(date)}T${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
}

export function toTimeInput(epoch?: number | null): string {
  if (typeof epoch !== 'number' || !Number.isFinite(epoch) || epoch <= 0) return '';
  const date = new Date(epoch * 1000);
  return `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
}

export function fromDatetimeInput(value: string): number | null {
  if (!value || !value.trim()) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  return Math.floor(date.getTime() / 1000);
}

/** 日期 key + HH:mm 组合成本地 epoch 秒。 */
export function fromDateAndTime(dateKey: string, time: string): number | null {
  const base = parseDateKey(dateKey);
  if (!base) return null;
  const match = /^(\d{1,2}):(\d{2})$/.exec((time || '').trim());
  if (!match) return null;
  const hour = Number(match[1]);
  const minute = Number(match[2]);
  if (hour > 23 || minute > 59) return null;
  return Math.floor(new Date(base.getFullYear(), base.getMonth(), base.getDate(), hour, minute, 0, 0).getTime() / 1000);
}

export function fromDateInput(dateKey: string): number | null {
  const base = parseDateKey(dateKey);
  if (!base) return null;
  return Math.floor(new Date(base.getFullYear(), base.getMonth(), base.getDate(), 9, 0, 0, 0).getTime() / 1000);
}

export function clockLabel(epoch?: number | null): string {
  if (typeof epoch !== 'number' || !Number.isFinite(epoch) || epoch <= 0) return '--:--';
  const date = new Date(epoch * 1000);
  return `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
}

const WEEKDAY_LABELS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

export function weekdayLabel(key: string): string {
  const date = parseDateKey(key);
  return date ? WEEKDAY_LABELS[date.getDay()] : '';
}

/** 相对日期 key 的中文标签：今天 / 明天 / 昨天 / 后天 / M月D日（跨年带年份）。 */
export function relativeDateLabel(key: string): string {
  const date = parseDateKey(key);
  if (!date) return key || '日期未知';
  const today = todayDateKey();
  if (key === today) return '今天';
  if (key === addDaysToKey(today, 1)) return '明天';
  if (key === addDaysToKey(today, -1)) return '昨天';
  if (key === addDaysToKey(today, 2)) return '后天';
  const now = new Date();
  if (date.getFullYear() === now.getFullYear()) {
    return `${date.getMonth() + 1}月${date.getDate()}日`;
  }
  return `${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日`;
}

/** 带星期的日期标签：今天 · 12月26日 周五。 */
export function dateKeyFullLabel(key: string): string {
  const date = parseDateKey(key);
  if (!date) return key || '日期未知';
  const base = relativeDateLabel(key);
  const monthDay = `${date.getMonth() + 1}月${date.getDate()}日`;
  if (base === '今天' || base === '明天' || base === '昨天' || base === '后天') {
    return `${base} · ${monthDay} ${WEEKDAY_LABELS[date.getDay()]}`;
  }
  return `${base} ${WEEKDAY_LABELS[date.getDay()]}`;
}

/** 绝对时间（用于「编辑」等场景）：YYYY-MM-DD HH:mm。 */
export function dateTimeLabel(epoch?: number | null): string {
  if (typeof epoch !== 'number' || !Number.isFinite(epoch) || epoch <= 0) return '未设置';
  const date = new Date(epoch * 1000);
  return `${dateKeyOfDate(date)} ${clockLabel(epoch)}`;
}

/** 友好的时间标签：今天 14:00 / 明天 09:30 / 12月28日 10:00 / 2027年1月3日 10:00。 */
export function friendlyDateTime(epoch?: number | null): string {
  if (typeof epoch !== 'number' || !Number.isFinite(epoch) || epoch <= 0) return '未设置';
  const key = dateKeyFromEpoch(epoch);
  const rel = relativeDateLabel(key);
  const clock = clockLabel(epoch);
  if (rel === '今天' || rel === '明天' || rel === '昨天' || rel === '后天') return `${rel} ${clock}`;
  return `${rel} ${clock}`;
}

export function isoDateOfEpoch(epoch?: number | null): string {
  return dateKeyFromEpoch(epoch) || '';
}

export function clampNumber(value: unknown, fallback: number, min: number, max: number): number {
  const parsed = typeof value === 'number' ? value : Number(value);
  if (!Number.isFinite(parsed)) return fallback;
  return Math.max(min, Math.min(max, parsed));
}
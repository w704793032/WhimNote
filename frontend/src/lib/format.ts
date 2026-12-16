import type { BadgeTone, SessionStatus } from '../types';

const pad = (value: number): string => value.toString().padStart(2, '0');

export function toDate(epochSeconds?: number | null): Date | null {
  if (typeof epochSeconds !== 'number' || !Number.isFinite(epochSeconds) || epochSeconds <= 0) {
    return null;
  }
  return new Date(epochSeconds * 1000);
}

/** 聊天时间：HH:MM */
export function formatClock(epochSeconds?: number | null): string {
  const date = toDate(epochSeconds);
  if (!date) return '--:--';
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** 完整时间：YYYY-MM-DD HH:MM */
export function formatDateTime(epochSeconds?: number | null): string {
  const date = toDate(epochSeconds);
  if (!date) return '—';
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(
    date.getHours(),
  )}:${pad(date.getMinutes())}`;
}

/** 相对时间：刚刚 / N 分钟前 / N 小时前 / 具体时间 */
export function formatRelative(epochSeconds?: number | null): string {
  const date = toDate(epochSeconds);
  if (!date) return '—';
  const diff = Math.floor(Date.now() / 1000 - epochSeconds!);
  if (diff <= 45) return '刚刚';
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (diff < 86_400) return `${Math.floor(diff / 3600)} 小时前`;
  if (diff < 7 * 86_400) return `${Math.floor(diff / 86_400)} 天前`;
  return formatDateTime(epochSeconds);
}

/** 文件大小：1.2 MB / 320 KB / 8 B */
export function formatSize(bytes?: number | null): string {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB'];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const text = unit === 0 || Number.isInteger(value) ? String(Math.round(value)) : value.toFixed(1);
  return `${text} ${units[unit]}`;
}

export function isSameDay(a?: number | null, b?: number | null): boolean {
  const dateA = toDate(a);
  const dateB = toDate(b);
  if (!dateA || !dateB) return false;
  return (
    dateA.getFullYear() === dateB.getFullYear() &&
    dateA.getMonth() === dateB.getMonth() &&
    dateA.getDate() === dateB.getDate()
  );
}

/** 日期分隔标签：今天 / 昨天 / 8月12日 / 2024年8月12日 */
export function formatDateLabel(epochSeconds?: number | null): string {
  const date = toDate(epochSeconds);
  if (!date) return '未知日期';
  const now = new Date();
  if (isSameDay(epochSeconds, now.getTime() / 1000)) return '今天';
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  if (isSameDay(epochSeconds, yesterday.getTime() / 1000)) return '昨天';
  if (date.getFullYear() === now.getFullYear()) {
    return `${date.getMonth() + 1}月${date.getDate()}日`;
  }
  return `${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日`;
}

export function sessionStatusMeta(status: SessionStatus | null | undefined): {
  label: string;
  tone: BadgeTone;
} {
  switch (status) {
    case 'active':
      return { label: '记录中', tone: 'active' };
    case 'archived':
      return { label: '已归档', tone: 'archived' };
    case 'discarded':
      return { label: '已丢弃', tone: 'muted' };
    default:
      return { label: '无进行中纪要', tone: 'muted' };
  }
}

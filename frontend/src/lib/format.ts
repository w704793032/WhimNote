import type { BadgeTone, JsonlImportStats, SessionStatus } from '../types';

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

const ERROR_TYPE_LABELS: Record<string, string> = {
  rate_limit: '请求限流',
  timeout: '调用超时',
  overload: '服务过载',
  network: '网络错误',
  auth: '鉴权失败',
  config: '配置错误',
  bad_request: '请求参数错误',
  invalid_json: '返回格式异常',
  invalid_response: '返回格式异常',
  empty: '空响应',
  provider_error: '模型服务错误',
  http_error: 'HTTP 错误',
  unknown: '未知错误',
};

/** 把后端 error_type 转为友好的中文说明（未知类型原样展示）。 */
export function errorTypeLabel(value?: string | null): string {
  const key = typeof value === 'string' ? value.trim() : '';
  if (!key) return '未知错误';
  return ERROR_TYPE_LABELS[key] ?? key;
}

/** JSONL 导入统计的一句话摘要（toast / 历史抽屉用）。 */
export function formatImportStats(stats: JsonlImportStats | null | undefined): string {
  if (!stats || typeof stats !== 'object') return '导入完成';
  const count = (value: unknown): number | null =>
    typeof value === 'number' && Number.isFinite(value) ? value : null;
  const parts: string[] = [];
  const messages = count(stats.messages);
  if (messages !== null) parts.push(`${messages} 条记录`);
  const attachments = count(stats.attachments);
  if (attachments !== null) parts.push(`${attachments} 个附件`);
  const labels = count(stats.labels);
  if (labels !== null && labels > 0) parts.push(`${labels} 个标签`);
  const artifacts = count(stats.summary_artifacts);
  if (artifacts !== null && artifacts > 0) parts.push(`${artifacts} 个总结版本`);
  const checkpoints = count(stats.checkpoints);
  if (checkpoints !== null && checkpoints > 0) parts.push(`${checkpoints} 个检查点`);
  const docs = count(stats.ai_documents);
  if (docs !== null && docs > 0) parts.push(`${docs} 份 AI 排版`);
  const bytes = count(stats.bytes);
  if (bytes !== null && bytes > 0) parts.push(formatSize(bytes));
  return parts.length > 0 ? parts.join(' · ') : '导入完成';
}

// v0.6 事务/记忆域的展示标签与选项（前端统一文案）。

export function taskKindLabel(value?: string | null): string {
  if (value === 'promise') return '我答应';
  if (value === 'waiting') return '我在等';
  if (value === 'task') return '任务';
  return value || '任务';
}

export function taskKindTone(value?: string | null): 'accent' | 'info' | 'warn' | 'neutral' {
  if (value === 'promise') return 'accent';
  if (value === 'waiting') return 'warn';
  return 'neutral';
}

export function taskStatusLabel(value?: string | null): string {
  if (value === 'todo') return '待办';
  if (value === 'doing') return '进行中';
  if (value === 'done') return '已完成';
  if (value === 'cancelled') return '已取消';
  return value || '待办';
}

export function taskPriorityLabel(value?: number | null): string {
  if (value === 2) return '高优先级';
  if (value === 0) return '低优先级';
  return '中优先级';
}

export function memoryKindLabel(value?: string | null): string {
  if (value === 'preference') return '偏好';
  if (value === 'fact') return '事实';
  return value || '事实';
}

export function reminderStatusLabel(value?: string | null): string {
  if (value === 'scheduled') return '待触发';
  if (value === 'done') return '已完成';
  if (value === 'dismissed') return '已忽略';
  return value || '待触发';
}

export function recurrenceLabel(rule?: string | null): string {
  const text = (rule || '').trim();
  if (!text) return '不重复';
  const upper = text.toUpperCase();
  const base = upper.includes('FREQ=DAILY') ? '每天' : upper.includes('FREQ=WEEKLY') ? '每周' : upper.includes('FREQ=MONTHLY') ? '每月' : text;
  const extras: string[] = [];
  const interval = /INTERVAL=(\d+)/.exec(upper);
  if (interval && Number(interval[1]) > 1) extras.push(`每 ${interval[1]} 次`);
  const count = /COUNT=(\d+)/.exec(upper);
  if (count) extras.push(`共 ${count[1]} 次`);
  if (/UNTIL=/.test(upper)) extras.push('到期结束');
  return extras.length > 0 ? `${base} · ${extras.join(' · ')}` : base;
}

export const RECURRENCE_OPTIONS: { value: string; label: string }[] = [
  { value: '', label: '不重复' },
  { value: 'FREQ=DAILY', label: '每天' },
  { value: 'FREQ=WEEKLY', label: '每周' },
  { value: 'FREQ=MONTHLY', label: '每月' },
];

export function docTypeLabel(value?: string | null): string {
  if (value === 'message') return '记录原文';
  if (value === 'summary') return '纪要总结';
  if (value === 'memory') return '长期记忆';
  if (value === 'agent') return '助理对话';
  if (value === 'trip') return '行程';
  return value || '记录';
}

export function objectTypeLabel(value?: string | null): string {
  if (value === 'task') return '任务';
  if (value === 'reminder') return '提醒';
  if (value === 'calendar_event') return '日程';
  if (value === 'memory_item') return '记忆';
  return value || '对象';
}
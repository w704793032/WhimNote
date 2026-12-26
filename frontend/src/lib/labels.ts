// 消息标签的固定集合、中文名与颜色 tone（与后端 labels.LABEL_OPTIONS 对齐）。
import type { MessageLabel } from '../types';

export interface LabelOption {
  value: MessageLabel;
  label: string;
  tone: string;
  description: string;
}

export const LABEL_OPTIONS: LabelOption[] = [
  { value: 'decision', label: '决议', tone: 'decision', description: '已拍板或确认的决定' },
  { value: 'action', label: '待办', tone: 'action', description: '需要跟进的行动项' },
  { value: 'evidence', label: '证据', tone: 'evidence', description: '事实、数据或来源依据' },
  { value: 'key', label: '重点', tone: 'key', description: '关键结论或必须记住的信息' },
  { value: 'question', label: '存疑', tone: 'question', description: '尚未确认、需要核实的问题' },
];

const LABEL_MAP: Record<string, LabelOption> = Object.fromEntries(
  LABEL_OPTIONS.map((option) => [option.value, option]),
);

export function labelMeta(value: string): LabelOption {
  return (
    LABEL_MAP[value] ?? {
      value: value as MessageLabel,
      label: value,
      tone: 'muted',
      description: '',
    }
  );
}

/** 把后端/本地数据里的标签收敛为合法、去重、固定顺序的列表（未知标签忽略）。 */
export function normalizeLabels(raw: unknown): MessageLabel[] {
  let values: unknown[] = [];
  if (Array.isArray(raw)) values = raw;
  else if (typeof raw === 'string') values = raw.split(',');
  const chosen = new Set<string>();
  for (const item of values) {
    if (typeof item !== 'string') continue;
    const value = item.trim();
    if (value && LABEL_MAP[value]) chosen.add(value);
  }
  return LABEL_OPTIONS.map((option) => option.value).filter((value) => chosen.has(value));
}

/** 切换一个标签；返回保持固定顺序的新列表（不修改入参）。 */
export function toggleLabelValue(current: readonly string[], value: MessageLabel): MessageLabel[] {
  const set = new Set<string>(current);
  if (set.has(value)) set.delete(value);
  else set.add(value);
  return LABEL_OPTIONS.map((option) => option.value).filter((item) => set.has(item));
}

/** 结构化总结内容的容错解析与清洗。 */
import type { ActionItem, Topic } from '../types';

export function asStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === 'string' && item.trim().length > 0);
}

export function asTopics(value: unknown): Topic[] {
  if (!Array.isArray(value)) return [];
  return value
    .filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
    .map((item) => ({
      title: typeof item.title === 'string' && item.title.trim() ? item.title : '未命名主题',
      points: asStringArray(item.points),
    }));
}

export function asActionItems(value: unknown): ActionItem[] {
  if (!Array.isArray(value)) return [];
  return value
    .filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
    .map((item) => ({
      task: typeof item.task === 'string' ? item.task : '',
      owner: typeof item.owner === 'string' ? item.owner : null,
      due: typeof item.due === 'string' ? item.due : null,
    }))
    .filter((item) => item.task.trim().length > 0);
}

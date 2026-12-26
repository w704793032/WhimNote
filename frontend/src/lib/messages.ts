import type { ChatMessage, MessageListResponse } from '../types';
import { normalizeLabels } from './labels';

export function normalizeMessageList(response: MessageListResponse | null | undefined): ChatMessage[] {
  const items = response && Array.isArray(response.items) ? response.items : [];
  return items
    .filter((item): item is ChatMessage => Boolean(item) && typeof item === 'object')
    .map((item) => ({
      ...item,
      attachments: Array.isArray(item.attachments) ? item.attachments : [],
      text: typeof item.text === 'string' ? item.text : null,
      labels: normalizeLabels(item.labels),
      source_url: typeof item.source_url === 'string' ? item.source_url : '',
      source_title: typeof item.source_title === 'string' ? item.source_title : '',
    }));
}

export function sortMessages(items: ChatMessage[], bySeq: boolean): ChatMessage[] {
  return [...items].sort((a, b) => {
    if (bySeq && a.seq !== b.seq) return a.seq - b.seq;
    if (a.created_at !== b.created_at) return a.created_at - b.created_at;
    return a.id.localeCompare(b.id);
  });
}

function attachmentSignature(list: ChatMessage['attachments']): string {
  return list
    .map(
      (item) =>
        `${item.id}:${item.usage_mode ?? ''}:${item.resolved_role ?? ''}:${item.vision_status ?? ''}:${item.caption ?? ''}:${item.parse_status ?? ''}:${item.parse_error ?? ''}`,
    )
    .join('|');
}

export function sameMessageList(a: ChatMessage[], b: ChatMessage[]): boolean {
  if (a.length !== b.length) return false;
  for (let index = 0; index < a.length; index += 1) {
    const left = a[index];
    const right = b[index];
    if (!left || !right) return false;
    if (left.id !== right.id) return false;
    if ((left.text ?? '') !== (right.text ?? '')) return false;
    if ((left.labels ?? []).join(',') !== (right.labels ?? []).join(',')) return false;
    if ((left.source_url ?? '') !== (right.source_url ?? '')) return false;
    if ((left.source_title ?? '') !== (right.source_title ?? '')) return false;
    if (attachmentSignature(left.attachments ?? []) !== attachmentSignature(right.attachments ?? [])) {
      return false;
    }
  }
  return true;
}

export function withMessage(
  list: ChatMessage[],
  message: ChatMessage,
  bySeq: boolean,
): ChatMessage[] {
  const next = list.filter((item) => item.id !== message.id);
  next.push({
    ...message,
    attachments: Array.isArray(message.attachments) ? message.attachments : [],
    labels: normalizeLabels(message.labels),
    source_url: typeof message.source_url === 'string' ? message.source_url : '',
    source_title: typeof message.source_title === 'string' ? message.source_title : '',
  });
  return sortMessages(next, bySeq);
}

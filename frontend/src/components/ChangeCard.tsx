// change_set 卡片：展示建议/已生效变更，提供 确认(接受) / 拒绝(忽略) / 撤销。
import { useState } from 'react';
import { api, errorMessage } from '../api';
import type { Change, ChangeItem, NotifyFn } from '../types';
import { dateTimeLabel } from '../views/date';
import { Icon } from './Icon';
import { SimpleMarkdown } from './SimpleMarkdown';

const OBJECT_TYPE_LABELS: Record<string, string> = {
  task: '任务',
  reminder: '提醒',
  calendar_event: '日程',
  memory_item: '记忆',
};

const ACTION_LABELS: Record<string, string> = { create: '新建', update: '修改', delete: '删除' };

const ORIGIN_LABELS: Record<string, string> = {
  inbox: '收件箱建议',
  assistant: '助理',
  user: '手动',
  job: '后台任务',
  system: '系统',
};

const STATUS_LABELS: Record<string, string> = {
  pending: '待确认',
  applied: '已生效',
  rejected: '已拒绝',
  undone: '已撤销',
  expired: '已过期',
};

const STATUS_ICONS: Record<string, 'clock' | 'check' | 'close' | 'back' | 'alert'> = {
  pending: 'clock',
  applied: 'check',
  rejected: 'close',
  undone: 'back',
  expired: 'alert',
};

const FIELD_ORDER: string[] = [
  'title',
  'text',
  'content',
  'detail',
  'kind',
  'subject',
  'due_at',
  'remind_at',
  'start_at',
  'end_at',
  'all_day',
  'recurrence_rule',
  'status',
  'priority',
  'location',
  'notes',
  'counterparty',
  'project',
  'valid_from',
  'valid_until',
];

const FIELD_LABELS: Record<string, string> = {
  title: '标题',
  text: '内容',
  content: '内容',
  detail: '详情',
  kind: '类型',
  subject: '主题',
  due_at: '截止',
  remind_at: '提醒时间',
  start_at: '开始',
  end_at: '结束',
  all_day: '全天',
  recurrence_rule: '重复',
  status: '状态',
  priority: '优先级',
  location: '地点',
  notes: '备注',
  counterparty: '对方',
  project: '项目',
  valid_from: '生效时间',
  valid_until: '失效时间',
  task_id: '关联任务',
  event_id: '关联日程',
  timezone: '时区',
  channels: '提醒方式',
};

const META_FIELDS = new Set([
  'id',
  'owner_id',
  'created_at',
  'updated_at',
  'completed_at',
  'source_refs',
  'source_refs_json',
  'last_fired_at',
  'event_id',
  'task_id',
  'trip_id',
  'trip_version',
]);

const TIME_FIELDS = new Set(['due_at', 'remind_at', 'start_at', 'end_at', 'next_fire_at', 'valid_from', 'valid_until', 'last_fired_at']);

function taskKindLabel(value: unknown): string {
  return value === 'promise' ? '承诺' : value === 'waiting' ? '等待' : value === 'task' ? '任务' : String(value ?? '');
}

function memoryKindLabel(value: unknown): string {
  return value === 'preference' ? '偏好' : value === 'fact' ? '事实' : String(value ?? '');
}

function taskStatusLabel(value: unknown): string {
  return value === 'todo' ? '待办' : value === 'doing' ? '进行中' : value === 'done' ? '已完成' : value === 'cancelled' ? '已取消' : String(value ?? '');
}

function reminderStatusLabel(value: unknown): string {
  return value === 'scheduled' ? '待触发' : value === 'done' ? '已完成' : value === 'dismissed' ? '已忽略' : String(value ?? '');
}

function memoryStatusLabel(value: unknown): string {
  return value === 'active' ? '生效中' : value === 'superseded' ? '已被新值取代' : value === 'deleted' ? '已遗忘' : String(value ?? '');
}

function formatFieldValue(key: string, value: unknown, objectType: string): string {
  if (value === null || value === undefined || value === '') return '（空）';
  if (TIME_FIELDS.has(key) && typeof value === 'number' && Number.isFinite(value)) {
    return value > 0 ? dateTimeLabel(value) : '未设置';
  }
  if (key === 'all_day') return value === true || value === 1 ? '是' : '否';
  if (key === 'priority') {
    const num = typeof value === 'number' ? value : Number(value);
    return num >= 2 ? '高' : num === 0 ? '低' : '中';
  }
  if (key === 'kind') {
    if (objectType === 'task') return taskKindLabel(value);
    if (objectType === 'memory_item') return memoryKindLabel(value);
    return String(value);
  }
  if (key === 'status') {
    if (objectType === 'task') return taskStatusLabel(value);
    if (objectType === 'reminder') return reminderStatusLabel(value);
    if (objectType === 'memory_item') return memoryStatusLabel(value);
    return String(value);
  }
  if (key === 'recurrence_rule') {
    const rule = String(value);
    if (rule.includes('FREQ=DAILY')) return `每天（${rule}）`;
    if (rule.includes('FREQ=WEEKLY')) return `每周（${rule}）`;
    if (rule.includes('FREQ=MONTHLY')) return `每月（${rule}）`;
    return rule;
  }
  if (key === 'channels') {
    if (Array.isArray(value)) return value.map((item) => (item === 'in_app' ? '站内' : item === 'email' ? '邮件' : String(item))).join('、');
    return String(value);
  }
  if (Array.isArray(value)) return value.length > 0 ? `[${value.length} 项]` : '（空）';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

interface ItemDescription {
  heading: string;
  fields: { key: string; label: string; text: string }[];
}

function describeItem(item: ChangeItem): ItemDescription {
  const objectType = String(item.object_type ?? '');
  const action = String(item.action ?? '');
  const before = asRecord(item.before);
  const after = asRecord(item.after);
  const objectLabel = OBJECT_TYPE_LABELS[objectType] ?? (objectType || '对象');
  const actionLabel = ACTION_LABELS[action] ?? action;
  const fields: { key: string; label: string; text: string }[] = [];
  const primary = (record: Record<string, unknown> | null): string => {
    if (!record) return '';
    for (const key of ['title', 'text', 'content', 'name']) {
      const value = record[key];
      if (typeof value === 'string' && value.trim()) return value.trim();
    }
    return '';
  };
  const labelFor = (key: string) => FIELD_LABELS[key] ?? key;
  if (action === 'update') {
    const afterRecord = after ?? {};
    const keys = Object.keys(afterRecord).filter(
      (key) => !META_FIELDS.has(key) && !key.endsWith('_json') && (FIELD_ORDER.includes(key) || FIELD_LABELS[key]),
    );
    for (const key of keys) {
      const nextValue = afterRecord[key];
      const prevValue = before ? before[key] : undefined;
      if (JSON.stringify(prevValue) === JSON.stringify(nextValue)) continue;
      const nextText = formatFieldValue(key, nextValue, objectType);
      const prevText = formatFieldValue(key, prevValue, objectType);
      fields.push({ key, label: labelFor(key), text: `${prevText} → ${nextText}` });
    }
  } else {
    const record = action === 'delete' ? before : after;
    if (record) {
      for (const key of FIELD_ORDER) {
        if (!(key in record)) continue;
        const value = record[key];
        if (value === null || value === undefined || value === '') continue;
        if (Array.isArray(value) && value.length === 0) continue;
        fields.push({ key, label: labelFor(key), text: formatFieldValue(key, value, objectType) });
      }
    }
  }
  const headingText = primary(action === 'delete' ? before : (after ?? before));
  const heading = headingText || `${actionLabel}${objectLabel}`;
  return { heading, fields };
}

interface ChangeCardProps {
  change: Change;
  notify?: NotifyFn;
  /** 卡片内操作成功后回调：传入更新后的 change；失败/需刷新时传 null。 */
  onChanged?: (change: Change | null) => void | Promise<void>;
  compact?: boolean;
}

export function ChangeCard({ change, notify, onChanged, compact = false }: ChangeCardProps) {
  const [busy, setBusy] = useState<'confirm' | 'reject' | 'undo' | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const status = String(change.status ?? 'pending');
  const origin = String(change.origin ?? '');
  const isInbox = origin === 'inbox';
  const isPending = status === 'pending';
  const isApplied = status === 'applied';
  const canAct = isPending || isApplied;
  const items = Array.isArray(change.items) ? change.items : [];
  const statusLabel = STATUS_LABELS[status] ?? status;
  const originLabel = ORIGIN_LABELS[origin] ?? origin ?? '变更';
  const sourceCount = Array.isArray(change.source_refs) ? change.source_refs.length : 0;

  const runAction = async (kind: 'confirm' | 'reject' | 'undo') => {
    if (busy) return;
    setBusy(kind);
    setActionError(null);
    try {
      const response =
        kind === 'confirm'
          ? await api.confirmChange(change.id)
          : kind === 'reject'
            ? await api.rejectChange(change.id)
            : await api.undoChange(change.id);
      const updated = response?.change;
      if (!updated) throw new Error('后端未返回变更结果，请刷新后重试');
      if (kind === 'confirm') {
        notify?.(
          isInbox ? '已接受建议并写入。' : '已确认并应用变更。',
          'success',
        );
      } else if (kind === 'reject') {
        notify?.(isInbox ? '已忽略该建议。' : '已拒绝该变更，不会写入。', 'info');
      } else {
        notify?.('已撤销此次变更。', 'success');
      }
      await onChanged?.(updated);
    } catch (failure) {
      const message = errorMessage(failure);
      setActionError(message);
      notify?.(message, 'error');
      await onChanged?.(null);
    } finally {
      setBusy(null);
    }
  };

  return (
    <article
      className={`chg-card chg-status-${status}${compact ? ' is-compact' : ''}`}
      aria-label={`变更：${change.title || statusLabel}`}
      data-change-id={change.id}
      data-change-status={status}
    >
      <header className="chg-head">
        <div className="chg-head-tags">
          <span className="chg-origin">{originLabel}</span>
          <span className={`chg-status is-${status}`}>
            <Icon name={STATUS_ICONS[status] ?? 'clock'} size={12} />
            {statusLabel}
          </span>
        </div>
        {typeof change.created_at === 'number' && change.created_at > 0 ? (
          <span className="chg-time">{dateTimeLabel(change.created_at)}</span>
        ) : null}
      </header>

      <h4 className="chg-title">{change.title || (items[0] ? describeItem(items[0]).heading : '未命名变更')}</h4>
      {change.summary_md ? <SimpleMarkdown text={change.summary_md} className="chg-summary" /> : null}

      {items.length > 0 ? (
        <ul className="chg-items">
          {items.map((item, index) => {
            const described = describeItem(item);
            return (
              <li className="chg-item" key={`${change.id}-${index}`}>
                <div className="chg-item-head">
                  <span className={`chg-action is-${item.action}`}>
                    {ACTION_LABELS[String(item.action)] ?? String(item.action)}
                  </span>
                  <span className="chg-object-type">{OBJECT_TYPE_LABELS[String(item.object_type)] ?? String(item.object_type)}</span>
                  <span className="chg-item-heading">{described.heading}</span>
                </div>
                {described.fields.length > 0 ? (
                  <dl className="chg-fields">
                    {described.fields.map((field) => (
                      <div className="chg-field" key={field.key}>
                        <dt>{field.label}</dt>
                        <dd>{field.text}</dd>
                      </div>
                    ))}
                  </dl>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="chg-no-items">该变更集没有可展示的明细。</p>
      )}

      {sourceCount > 0 ? (
        <div className="chg-sources" title="此变更引用的原文/消息来源数">
          <Icon name="link" size={12} />
          来源 {sourceCount} 条
        </div>
      ) : null}

      {actionError ? (
        <div className="chg-error" role="alert">
          <Icon name="alert" size={13} />
          <span>{actionError}</span>
        </div>
      ) : null}

      {canAct ? (
        <footer className="chg-actions">
          {isPending ? (
            <>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={busy !== null}
                aria-label={isInbox ? '接受建议（确认并应用）' : '确认并应用'}
                onClick={() => void runAction('confirm')}
              >
                {busy === 'confirm' ? <span className="spinner" aria-hidden="true" /> : <Icon name="check" size={13} />}
                {isInbox ? '接受' : '确认'}
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                disabled={busy !== null}
                aria-label={isInbox ? '拒绝并忽略建议' : '拒绝该变更'}
                onClick={() => void runAction('reject')}
              >
                {busy === 'reject' ? <span className="spinner" aria-hidden="true" /> : <Icon name="close" size={13} />}
                {isInbox ? '忽略' : '拒绝'}
              </button>
              <span className="chg-hint">{isInbox ? '接受后才会写入，忽略不会产生对象' : '确认后才会写入，拒绝不会产生改动'}</span>
            </>
          ) : (
            <>
              <button
                type="button"
                className="btn btn-soft btn-sm"
                disabled={busy !== null}
                aria-label="撤销此次变更"
                onClick={() => void runAction('undo')}
              >
                {busy === 'undo' ? <span className="spinner" aria-hidden="true" /> : <Icon name="back" size={13} />}
                {busy === 'undo' ? '撤销中…' : '撤销'}
              </button>
              <span className="chg-hint">已写入；撤销会尝试恢复原状</span>
            </>
          )}
        </footer>
      ) : status === 'expired' ? (
        <p className="chg-terminal-note">变更已过期，未写入任何数据；可重新向助理提出。</p>
      ) : status === 'rejected' ? (
        <p className="chg-terminal-note">已拒绝，未写入任何数据。</p>
      ) : status === 'undone' ? (
        <p className="chg-terminal-note">已撤销，数据已恢复到变更前。</p>
      ) : null}
    </article>
  );
}
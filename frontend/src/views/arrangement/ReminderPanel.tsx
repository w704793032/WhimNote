// 安排 → 提醒：待触发/已完成/已忽略筛选；新建、编辑、完成、稍后（10 分钟/1 小时/明天 9 点）、忽略。
import { useCallback, useEffect, useState } from 'react';
import { api, errorMessage } from '../../api';
import type { EventStreamState, NotifyFn, Reminder } from '../../types';
import { useAutoReload } from '../../components/useAutoReload';
import { Icon } from '../../components/Icon';
import { Modal, Spinner } from '../../components/common';
import {
  V06Chip,
  V06Empty,
  V06Error,
  V06Loading,
  V06Notice,
  V06Tabs,
  type V06TabItem,
} from '../../components/v06';
import {
  addDaysToKey,
  fromDateAndTime,
  fromDatetimeInput,
  friendlyDateTime,
  toDatetimeInput,
  todayDateKey,
} from '../date';
import { RECURRENCE_OPTIONS, recurrenceLabel, reminderStatusLabel } from '../lifeLabels';

type ReminderFilter = 'scheduled' | 'done' | 'dismissed' | 'all';

const REMINDER_TABS: V06TabItem<ReminderFilter>[] = [
  { key: 'scheduled', label: '待触发' },
  { key: 'done', label: '已完成' },
  { key: 'dismissed', label: '已忽略' },
  { key: 'all', label: '全部' },
];

function defaultReminderInput(): string {
  const date = new Date(Date.now() + 3_600_000);
  date.setSeconds(0, 0);
  return toDatetimeInput(Math.floor(date.getTime() / 1000));
}

function sortReminders(items: unknown, filter: ReminderFilter): Reminder[] {
  const list = Array.isArray(items) ? (items as Reminder[]) : [];
  const valid = list.filter((item) => Boolean(item && typeof item === 'object' && typeof item.id === 'string'));
  return valid.sort((a, b) => {
    if (filter === 'scheduled') {
      return (a.next_fire_at ?? a.remind_at ?? 0) - (b.next_fire_at ?? b.remind_at ?? 0);
    }
    return (b.updated_at ?? b.remind_at ?? 0) - (a.updated_at ?? a.remind_at ?? 0);
  });
}

interface ReminderFormValues {
  text: string;
  remindAt: string;
  recurrence: string;
}

interface ReminderFormModalProps {
  reminder: Reminder | null;
  saving: boolean;
  error: string | null;
  onClose: () => void;
  onSubmit: (values: ReminderFormValues) => void;
}

function ReminderFormModal({ reminder, saving, error, onClose, onSubmit }: ReminderFormModalProps) {
  const editing = reminder !== null;
  const [text, setText] = useState(reminder?.text ?? '');
  const [remindAt, setRemindAt] = useState(reminder ? toDatetimeInput(reminder.remind_at) : defaultReminderInput());
  const [recurrence, setRecurrence] = useState(reminder?.recurrence_rule ?? '');
  const [localError, setLocalError] = useState<string | null>(null);
  const options = RECURRENCE_OPTIONS.some((item) => item.value === recurrence)
    ? RECURRENCE_OPTIONS
    : [...RECURRENCE_OPTIONS, { value: recurrence, label: `当前规则（${recurrence}）` }];

  const handleSubmit = () => {
    if (saving) return;
    if (!text.trim()) {
      setLocalError('请填写提醒内容。');
      return;
    }
    if (fromDatetimeInput(remindAt) === null) {
      setLocalError('请选择提醒时间。');
      return;
    }
    setLocalError(null);
    onSubmit({ text: text.trim(), remindAt, recurrence });
  };

  return (
    <Modal
      title={editing ? '编辑提醒' : '新建提醒'}
      description={editing ? '修改后按新的时间与重复规则重新安排下一次触发。' : '到点会在页面内提示并尝试弹出浏览器通知；页面需保持打开。' }
      closable={!saving}
      onClose={onClose}
      footer={
        <>
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={saving}>
            取消
          </button>
          <button type="button" className="btn btn-primary" onClick={handleSubmit} disabled={saving}>
            {saving ? <Spinner size={13} /> : <Icon name="bell" size={14} />}
            {saving ? '保存中…' : editing ? '保存修改' : '创建提醒'}
          </button>
        </>
      }
    >
      <form
        className="v06-form"
        onSubmit={(event) => {
          event.preventDefault();
          handleSubmit();
        }}
      >
        {localError || error ? <V06Notice tone="error">{localError || error}</V06Notice> : null}
        <label className="field-label" htmlFor="arr-reminder-text">提醒内容 *</label>
        <input
          id="arr-reminder-text"
          className="input"
          value={text}
          maxLength={300}
          autoFocus
          disabled={saving}
          placeholder="例如：下午三点交报告 / 周五提醒我给老王回电话"
          onChange={(event) => setText(event.target.value)}
        />
        <div className="v06-form-grid">
          <div className="v06-field">
            <label className="field-label" htmlFor="arr-reminder-time">提醒时间 *</label>
            <input
              id="arr-reminder-time"
              className="input"
              type="datetime-local"
              value={remindAt}
              disabled={saving}
              onChange={(event) => setRemindAt(event.target.value)}
            />
          </div>
          <div className="v06-field">
            <label className="field-label" htmlFor="arr-reminder-recurrence">重复</label>
            <select
              id="arr-reminder-recurrence"
              className="input select"
              value={recurrence}
              disabled={saving}
              onChange={(event) => setRecurrence(event.target.value)}
            >
              {options.map((item) => (
                <option value={item.value} key={item.value || 'none'}>
                  {item.label}
                </option>
              ))}
            </select>
          </div>
        </div>
        <p className="v06-hint">
          重复支持每天/每周/每月（可带次数）；触发后会按规则计算下一次。提醒到点会显示 toast，若已授权则同时弹浏览器通知。
        </p>
        <button type="submit" className="visually-hidden" tabIndex={-1} aria-hidden="true">保存</button>
      </form>
    </Modal>
  );
}

export function ReminderPanel({ notify, eventState }: { notify: NotifyFn; eventState: EventStreamState }) {
  const [filter, setFilter] = useState<ReminderFilter>('scheduled');
  const [reminders, setReminders] = useState<Reminder[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<Reminder | null>(null);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const bump = useCallback(() => setNonce((value) => value + 1), []);
  useAutoReload(eventState, bump);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    void (async () => {
      try {
        const response = await api.listReminders(filter === 'all' ? undefined : filter);
        if (cancelled) return;
        setReminders(sortReminders(response?.reminders, filter));
      } catch (failure) {
        if (!cancelled) setError(errorMessage(failure));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [filter, nonce]);

  const changeFilter = (next: ReminderFilter) => {
    if (next === filter) return;
    setReminders([]);
    setFilter(next);
  };

  const openNew = () => {
    setEditing(null);
    setFormError(null);
    setModalOpen(true);
  };

  const openEdit = (reminder: Reminder) => {
    setEditing(reminder);
    setFormError(null);
    setModalOpen(true);
  };

  const closeModal = () => {
    if (saving) return;
    setModalOpen(false);
    setEditing(null);
    setFormError(null);
  };

  const handleSave = async (values: ReminderFormValues) => {
    if (saving) return;
    setSaving(true);
    setFormError(null);
    try {
      const text = values.text.trim();
      const remind_at = fromDatetimeInput(values.remindAt);
      if (!text) throw new Error('请填写提醒内容。');
      if (remind_at === null) throw new Error('请选择提醒时间。');
      if (editing) {
        await api.updateReminder(editing.id, { text, remind_at, recurrence_rule: values.recurrence });
        notify('已更新提醒。', 'success');
      } else {
        const payload = values.recurrence
          ? { text, remind_at, recurrence_rule: values.recurrence }
          : { text, remind_at };
        await api.createReminder(payload);
        notify(`已创建提醒：${friendlyDateTime(remind_at)}`, 'success');
      }
      setModalOpen(false);
      setEditing(null);
      bump();
    } catch (failure) {
      setFormError(errorMessage(failure));
    } finally {
      setSaving(false);
    }
  };

  const runAction = async (
    reminder: Reminder,
    action: 'done' | 'snooze10' | 'snooze60' | 'tomorrow' | 'dismiss',
  ) => {
    if (busyId) return;
    if (action === 'dismiss' && !window.confirm(`忽略提醒「${reminder.text}」？忽略后不再触发。`)) return;
    setBusyId(reminder.id);
    try {
      if (action === 'done') {
        await api.doneReminder(reminder.id);
        notify(`已完成提醒：${reminder.text}`, 'success');
      } else if (action === 'dismiss') {
        await api.deleteReminder(reminder.id);
        notify('已忽略该提醒，不再触发。', 'info');
      } else if (action === 'tomorrow') {
        const until = fromDateAndTime(addDaysToKey(todayDateKey(), 1), '09:00');
        if (until === null) {
          await api.snoozeReminder(reminder.id, { minutes: 24 * 60 });
          notify(`已稍后提醒：${reminder.text}`, 'success');
        } else {
          await api.snoozeReminder(reminder.id, { until });
          notify(`已稍后到明天 09:00：${reminder.text}`, 'success');
        }
      } else {
        const minutes = action === 'snooze10' ? 10 : 60;
        await api.snoozeReminder(reminder.id, { minutes });
        notify(`已稍后 ${minutes} 分钟提醒：${reminder.text}`, 'success');
      }
      bump();
    } catch (failure) {
      notify(errorMessage(failure), 'error');
    } finally {
      setBusyId(null);
    }
  };

  const emptyText: Record<ReminderFilter, string> = {
    scheduled: '没有待触发的提醒。新建一条，或让助理替你设个提醒。',
    done: '还没有已完成的提醒。',
    dismissed: '还没有被忽略的提醒。',
    all: '还没有任何提醒。',
  };

  return (
    <section className="arr-panel" aria-label="提醒">
      <div className="arr-toolbar">
        <V06Tabs items={REMINDER_TABS} active={filter} onChange={changeFilter} ariaLabel="提醒筛选" />
        <button type="button" className="btn btn-primary btn-sm" onClick={openNew}>
          <Icon name="plus" size={14} />
          新建提醒
        </button>
      </div>
      <p className="v06-hint arr-hint">
        待触发的提醒会按时间排序；到点后页面内弹 toast（已授权时同时弹浏览器通知）。重复提醒完成后停止后续触发。
      </p>

      {error && reminders.length > 0 ? (
        <V06Notice tone="error" onClose={() => setError(null)}>
          <span>
            提醒加载失败：{error}{' '}
            <button type="button" className="v06-linkbtn" onClick={bump}>重试</button>
          </span>
        </V06Notice>
      ) : null}

      {loading && reminders.length === 0 ? (
        <V06Loading label="正在加载提醒…" />
      ) : error && reminders.length === 0 ? (
        <V06Error message={error} onRetry={bump} />
      ) : reminders.length === 0 ? (
        <V06Empty
          icon="bell"
          title="这里还没有提醒"
          description={emptyText[filter]}
          action={
            <button type="button" className="btn btn-soft btn-sm" onClick={openNew}>
              <Icon name="plus" size={13} />
              新建提醒
            </button>
          }
        />
      ) : (
        <ul className="arr-reminder-list">
          {reminders.map((reminder) => {
            const status = reminder.status ?? 'scheduled';
            const scheduled = status === 'scheduled';
            const busy = busyId === reminder.id;
            const nextAt = reminder.next_fire_at ?? reminder.remind_at;
            const channels = Array.isArray(reminder.channels) ? reminder.channels : [];
            return (
              <li className={`arr-reminder is-${status}`} key={reminder.id}>
                <div className="arr-reminder-main">
                  <div className="arr-reminder-titleline">
                    <Icon name="bell" size={14} />
                    <span className="arr-reminder-text">{reminder.text || '提醒'}</span>
                    <V06Chip
                      label={reminderStatusLabel(status)}
                      tone={status === 'scheduled' ? 'info' : status === 'done' ? 'ok' : 'neutral'}
                    />
                    {reminder.recurrence_rule ? (
                      <V06Chip label={recurrenceLabel(reminder.recurrence_rule)} tone="accent" />
                    ) : null}
                    {reminder.task_id ? <V06Chip label="关联任务" tone="neutral" /> : null}
                    {channels.includes('email') ? <V06Chip label="含邮件" tone="neutral" /> : null}
                  </div>
                  <div className="arr-reminder-meta">
                    <span>
                      <Icon name="clock" size={12} />{' '}
                      {scheduled ? `下次 ${friendlyDateTime(nextAt)}` : `提醒时间 ${friendlyDateTime(reminder.remind_at)}`}
                    </span>
                    {scheduled && reminder.next_fire_at && reminder.next_fire_at !== reminder.remind_at ? (
                      <span>首次 {friendlyDateTime(reminder.remind_at)}</span>
                    ) : null}
                    {reminder.last_fired_at ? <span>上次触发 {friendlyDateTime(reminder.last_fired_at)}</span> : null}
                  </div>
                </div>
                <div className="arr-reminder-actions">
                  {busy ? <Spinner size={13} /> : null}
                  {scheduled ? (
                    <>
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        disabled={busyId !== null}
                        onClick={() => void runAction(reminder, 'done')}
                      >
                        <Icon name="check" size={13} />
                        完成
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        disabled={busyId !== null}
                        onClick={() => void runAction(reminder, 'snooze10')}
                      >
                        稍后 10 分钟
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        disabled={busyId !== null}
                        onClick={() => void runAction(reminder, 'snooze60')}
                      >
                        1 小时
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        disabled={busyId !== null}
                        onClick={() => void runAction(reminder, 'tomorrow')}
                      >
                        明天 09:00
                      </button>
                    </>
                  ) : null}
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    disabled={busyId !== null}
                    onClick={() => openEdit(reminder)}
                  >
                    <Icon name="edit" size={13} />
                    编辑
                  </button>
                  {scheduled ? (
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm arr-danger-btn"
                      disabled={busyId !== null}
                      onClick={() => void runAction(reminder, 'dismiss')}
                    >
                      <Icon name="close" size={13} />
                      忽略
                    </button>
                  ) : null}
                </div>
              </li>
            );
          })}
        </ul>
      )}

      {modalOpen ? (
        <ReminderFormModal
          key={editing ? editing.id : 'new-reminder'}
          reminder={editing}
          saving={saving}
          error={formError}
          onClose={closeModal}
          onSubmit={(values) => void handleSave(values)}
        />
      ) : null}
    </section>
  );
}
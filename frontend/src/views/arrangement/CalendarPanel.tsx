// 安排 → 日程：周视图（周一到周日）、切换周/日期、新建/编辑/删除、冲突提示、导出 ICS。
import { useCallback, useEffect, useState } from 'react';
import { api, errorMessage } from '../../api';
import type { CalendarEvent, CalendarEventInput, EventStreamState, NotifyFn } from '../../types';
import { useAutoReload } from '../../components/useAutoReload';
import { Icon } from '../../components/Icon';
import { Modal, Spinner } from '../../components/common';
import { V06Error, V06Loading, V06Notice } from '../../components/v06';
import {
  addDaysToKey,
  clockLabel,
  dateKeyFromEpoch,
  dateKeyFullLabel,
  endOfDayEpoch,
  fromDateAndTime,
  fromDatetimeInput,
  isValidDateKey,
  parseDateKey,
  startOfDayEpoch,
  todayDateKey,
  toDatetimeInput,
  weekDateKeys,
  weekdayLabel,
} from '../date';

function isAllDay(event: CalendarEvent): boolean {
  return event.all_day === true || event.all_day === 1;
}

function eventRangeLabel(event: CalendarEvent): string {
  if (isAllDay(event)) return '全天';
  return `${clockLabel(event.start_at)}–${clockLabel(event.end_at)}`;
}

function weekEpochRange(keys: string[]): { from?: number; to?: number } {
  const start = startOfDayEpoch(keys[0] ?? '');
  const endStart = startOfDayEpoch(keys[6] ?? '');
  return { from: start ?? undefined, to: endStart !== null ? endStart + 86_400 : undefined };
}

function weekRangeLabel(keys: string[]): string {
  const first = parseDateKey(keys[0]);
  const last = parseDateKey(keys[6]);
  if (!first || !last) return '';
  const firstLabel = `${first.getMonth() + 1}月${first.getDate()}日`;
  const lastLabel = `${last.getMonth() + 1}月${last.getDate()}日`;
  const yearPart =
    first.getFullYear() === last.getFullYear()
      ? `${first.getFullYear()}年`
      : `${first.getFullYear()}–${last.getFullYear()}年`;
  return `${yearPart}${firstLabel} – ${lastLabel}`;
}

function sortEvents(items: unknown): CalendarEvent[] {
  const list = Array.isArray(items) ? (items as CalendarEvent[]) : [];
  return list
    .filter((item) => Boolean(item && typeof item === 'object' && typeof item.id === 'string'))
    .sort((a, b) => (a.start_at ?? 0) - (b.start_at ?? 0) || (a.end_at ?? 0) - (b.end_at ?? 0));
}

/** 当前周内时间重叠的定时日程（全天事件不参与重叠判断）。 */
function overlapIds(items: CalendarEvent[]): Set<string> {
  const ids = new Set<string>();
  for (let i = 0; i < items.length; i += 1) {
    for (let j = i + 1; j < items.length; j += 1) {
      const a = items[i];
      const b = items[j];
      if (isAllDay(a) || isAllDay(b)) continue;
      if (a.start_at < b.end_at && b.start_at < a.end_at) {
        ids.add(a.id);
        ids.add(b.id);
      }
    }
  }
  return ids;
}

interface EventFormValues {
  title: string;
  allDay: boolean;
  start_at: number;
  end_at: number;
  location: string;
  notes: string;
}

interface EventFormModalProps {
  event: CalendarEvent | null;
  initialDate: string;
  saving: boolean;
  error: string | null;
  onClose: () => void;
  onSubmit: (values: EventFormValues) => void;
  onDelete?: (event: CalendarEvent) => void;
}

function EventFormModal({ event, initialDate, saving, error, onClose, onSubmit, onDelete }: EventFormModalProps) {
  const editing = event !== null;
  const initialStart =
    event && typeof event.start_at === 'number'
      ? event.start_at
      : (fromDateAndTime(initialDate, '09:00') ?? Math.floor(Date.now() / 1000));
  const initialEnd = event && typeof event.end_at === 'number' ? event.end_at : initialStart + 3600;
  const [title, setTitle] = useState(event?.title ?? '');
  const [allDay, setAllDay] = useState(event ? isAllDay(event) : false);
  const [start, setStart] = useState(toDatetimeInput(initialStart));
  const [end, setEnd] = useState(toDatetimeInput(initialEnd));
  const [location, setLocation] = useState(event?.location ?? '');
  const [notes, setNotes] = useState(event?.notes ?? '');
  const [localError, setLocalError] = useState<string | null>(null);

  const handleSubmit = () => {
    if (saving) return;
    if (!title.trim()) {
      setLocalError('请填写日程标题。');
      return;
    }
    const startEpochRaw = fromDatetimeInput(start);
    if (startEpochRaw === null) {
      setLocalError('请选择开始日期和时间。');
      return;
    }
    if (allDay) {
      const startKey = dateKeyFromEpoch(startEpochRaw);
      const rawEnd = fromDatetimeInput(end);
      const endKey = rawEnd === null ? startKey : dateKeyFromEpoch(rawEnd);
      const startDay = startOfDayEpoch(startKey);
      const endDay = endOfDayEpoch(endKey);
      if (startDay === null || endDay === null) {
        setLocalError('全天事件的日期无效，请重新选择。');
        return;
      }
      setLocalError(null);
      onSubmit({
        title: title.trim(),
        allDay: true,
        start_at: startDay,
        end_at: Math.max(startDay + 86_400, endDay),
        location: location.trim(),
        notes: notes.trim(),
      });
      return;
    }
    const rawEnd = fromDatetimeInput(end);
    const endEpoch = rawEnd === null ? startEpochRaw + 3600 : rawEnd;
    if (endEpoch <= startEpochRaw) {
      setLocalError('结束时间必须晚于开始时间。');
      return;
    }
    setLocalError(null);
    onSubmit({
      title: title.trim(),
      allDay: false,
      start_at: startEpochRaw,
      end_at: endEpoch,
      location: location.trim(),
      notes: notes.trim(),
    });
  };

  return (
    <Modal
      title={editing ? '编辑日程' : '新建日程'}
      description={editing ? '修改会立即生效并重新检查时间冲突。' : '时间重叠会给出提示，但不会阻止保存。' }
      closable={!saving}
      onClose={onClose}
      footer={
        <>
          {editing && event && onDelete ? (
            <button
              type="button"
              className="btn btn-ghost btn-sm arr-danger-btn v06-footer-left"
              disabled={saving}
              onClick={() => onDelete(event)}
            >
              <Icon name="trash" size={13} />
              删除日程
            </button>
          ) : null}
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={saving}>
            取消
          </button>
          <button type="button" className="btn btn-primary" onClick={handleSubmit} disabled={saving}>
            {saving ? <Spinner size={13} /> : <Icon name="check" size={14} />}
            {saving ? '保存中…' : editing ? '保存修改' : '创建日程'}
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
        <label className="field-label" htmlFor="cal-event-title">标题 *</label>
        <input
          id="cal-event-title"
          className="input"
          value={title}
          maxLength={200}
          autoFocus
          disabled={saving}
          placeholder="例如：产品评审会"
          onChange={(event) => setTitle(event.target.value)}
        />
        <div className="v06-form-grid">
          <div className="v06-field">
            <label className="field-label" htmlFor="cal-event-start">开始 *</label>
            <input
              id="cal-event-start"
              className="input"
              type="datetime-local"
              value={start}
              disabled={saving}
              onChange={(event) => setStart(event.target.value)}
            />
          </div>
          <div className="v06-field">
            <label className="field-label" htmlFor="cal-event-end">结束</label>
            <input
              id="cal-event-end"
              className="input"
              type="datetime-local"
              value={end}
              disabled={saving}
              onChange={(event) => setEnd(event.target.value)}
            />
          </div>
        </div>
        <label className="v06-check">
          <input
            type="checkbox"
            checked={allDay}
            disabled={saving}
            onChange={(event) => setAllDay(event.target.checked)}
          />
          <span>全天事件</span>
        </label>
        <p className="v06-hint">
          全天事件只取开始/结束日期的日期部分（结束日期含当天）；定时事件结束时间必须晚于开始时间。时间按本地时区保存与展示。
        </p>
        <div className="v06-form-grid">
          <div className="v06-field">
            <label className="field-label" htmlFor="cal-event-location">地点（可选）</label>
            <input
              id="cal-event-location"
              className="input"
              value={location}
              maxLength={200}
              disabled={saving}
              placeholder="例如：三楼会议室 / 线上"
              onChange={(event) => setLocation(event.target.value)}
            />
          </div>
        </div>
        <label className="field-label" htmlFor="cal-event-notes">备注（可选）</label>
        <textarea
          id="cal-event-notes"
          className="textarea"
          rows={3}
          maxLength={2000}
          value={notes}
          disabled={saving}
          placeholder="议程、准备材料、参会人…"
          onChange={(event) => setNotes(event.target.value)}
        />
        <button type="submit" className="visually-hidden" tabIndex={-1} aria-hidden="true">保存</button>
      </form>
    </Modal>
  );
}

export function CalendarPanel({ notify, eventState }: { notify: NotifyFn; eventState: EventStreamState }) {
  const [anchor, setAnchor] = useState<string>(() => todayDateKey());
  const [events, setEvents] = useState<CalendarEvent[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<CalendarEvent | null>(null);
  const [initialDate, setInitialDate] = useState<string>(() => todayDateKey());
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [saveConflicts, setSaveConflicts] = useState<{ title: string; conflicts: CalendarEvent[] } | null>(null);
  const [icsBusy, setIcsBusy] = useState(false);

  const bump = useCallback(() => setNonce((value) => value + 1), []);
  useAutoReload(eventState, bump);

  const weekKeys = weekDateKeys(anchor);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    void (async () => {
      try {
        const response = await api.listCalendarEvents(weekEpochRange(weekDateKeys(anchor)));
        if (cancelled) return;
        setEvents(sortEvents(response?.events));
      } catch (failure) {
        if (!cancelled) setError(errorMessage(failure));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [anchor, nonce]);

  const changeAnchor = (next: string) => {
    if (!isValidDateKey(next) || next === anchor) return;
    setEvents([]);
    setSaveConflicts(null);
    setAnchor(next);
  };

  const openNew = (dateKey?: string) => {
    if (saving || deleting) return;
    setEditing(null);
    setInitialDate(dateKey && isValidDateKey(dateKey) ? dateKey : anchor);
    setFormError(null);
    setModalOpen(true);
  };

  const openEdit = (event: CalendarEvent) => {
    if (saving || deleting) return;
    setEditing(event);
    setInitialDate(dateKeyFromEpoch(event.start_at) || anchor);
    setFormError(null);
    setModalOpen(true);
  };

  const closeModal = () => {
    if (saving || deleting) return;
    setModalOpen(false);
    setEditing(null);
    setFormError(null);
  };

  const handleSave = async (values: EventFormValues) => {
    if (saving || deleting) return;
    setSaving(true);
    setFormError(null);
    try {
      const payload: CalendarEventInput = {
        title: values.title,
        start_at: values.start_at,
        end_at: values.end_at,
        all_day: values.allDay,
        location: values.location,
        notes: values.notes,
      };
      const response = editing
        ? await api.updateCalendarEvent(editing.id, payload)
        : await api.createCalendarEvent(payload);
      const conflicts = Array.isArray(response?.conflicts)
        ? response.conflicts.filter((item): item is CalendarEvent => Boolean(item && typeof item === 'object' && item.id))
        : [];
      const savedTitle = response?.event?.title || values.title;
      setModalOpen(false);
      setEditing(null);
      if (conflicts.length > 0) {
        setSaveConflicts({ title: savedTitle, conflicts });
        notify(`「${savedTitle}」已保存，但与 ${conflicts.length} 个日程时间重叠。`, 'info');
      } else {
        setSaveConflicts(null);
        notify(editing ? `已更新日程：${savedTitle}` : `已创建日程：${savedTitle}`, 'success');
      }
      bump();
    } catch (failure) {
      setFormError(errorMessage(failure));
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (event: CalendarEvent) => {
    if (saving || deleting) return;
    if (!window.confirm(`确定删除日程「${event.title}」？此操作不可撤销。`)) return;
    setDeleting(true);
    setFormError(null);
    try {
      await api.deleteCalendarEvent(event.id);
      notify(`已删除日程：${event.title}`, 'success');
      setModalOpen(false);
      setEditing(null);
      bump();
    } catch (failure) {
      const message = errorMessage(failure);
      setFormError(message);
      notify(message, 'error');
    } finally {
      setDeleting(false);
    }
  };

  const handleExportIcs = async () => {
    if (icsBusy) return;
    setIcsBusy(true);
    try {
      const filename = await api.downloadCalendarIcs(weekEpochRange(weekDateKeys(anchor)));
      notify(`已开始下载 ${filename}`, 'success');
    } catch (failure) {
      notify(errorMessage(failure), 'error');
    } finally {
      setIcsBusy(false);
    }
  };

  const conflictIds = overlapIds(events);
  const eventsByDay = new Map<string, CalendarEvent[]>();
  for (const key of weekKeys) eventsByDay.set(key, []);
  for (const event of events) {
    let key = dateKeyFromEpoch(event.start_at);
    if (!eventsByDay.has(key)) key = weekKeys[0];
    eventsByDay.get(key)?.push(event);
  }
  const todayKey = todayDateKey();
  const busy = saving || deleting;

  return (
    <section className="arr-panel" aria-label="日程">
      <div className="cal-toolbar">
        <div className="cal-nav">
          <button
            type="button"
            className="icon-btn"
            aria-label="上一周"
            title="上一周"
            onClick={() => changeAnchor(addDaysToKey(anchor, -7))}
          >
            <Icon name="back" size={15} />
          </button>
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => changeAnchor(todayDateKey())}>
            本周
          </button>
          <button
            type="button"
            className="icon-btn"
            aria-label="下一周"
            title="下一周"
            onClick={() => changeAnchor(addDaysToKey(anchor, 7))}
          >
            <Icon name="chevron" size={15} />
          </button>
          <span className="cal-range">{weekRangeLabel(weekKeys)}</span>
        </div>
        <div className="cal-tools">
          <label className="cal-date-jump" title="跳到所选日期所在的一周">
            <span className="v06-hint">跳到</span>
            <input
              type="date"
              className="input cal-date-input"
              value={anchor}
              aria-label="选择日期"
              onChange={(event) => {
                const value = event.target.value;
                if (isValidDateKey(value)) changeAnchor(value);
              }}
            />
          </label>
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => void handleExportIcs()} disabled={icsBusy}>
            {icsBusy ? <Spinner size={13} /> : <Icon name="download" size={13} />}
            导出本周 ICS
          </button>
          <button type="button" className="btn btn-primary btn-sm" onClick={() => openNew()}>
            <Icon name="plus" size={14} />
            新建日程
          </button>
        </div>
      </div>

      <p className="v06-hint arr-hint">
        周一到周日按天显示；点某天的 + 在该天新建，点日程可编辑。定时日程时间重叠会标出「时间重叠」，保存时也会提示。
      </p>

      {saveConflicts ? (
        <V06Notice tone="warn" onClose={() => setSaveConflicts(null)}>
          <span>
            「{saveConflicts.title}」已保存，但与以下日程时间重叠：
            {saveConflicts.conflicts
              .map((item) => `${item.title || '未命名日程'}（${eventRangeLabel(item)}）`)
              .join('；')}
            。可点击对应日程修改时间。
          </span>
        </V06Notice>
      ) : null}

      {error && events.length > 0 ? (
        <V06Notice tone="error" onClose={() => setError(null)}>
          <span>
            日程加载失败：{error}{' '}
            <button type="button" className="v06-linkbtn" onClick={bump}>重试</button>
          </span>
        </V06Notice>
      ) : null}

      {loading && events.length === 0 ? (
        <V06Loading label="正在加载本周日程…" />
      ) : error && events.length === 0 ? (
        <V06Error message={error} onRetry={bump} />
      ) : (
        <div className="cal-week" role="list" aria-label="本周日程">
          {weekKeys.map((key) => {
            const dayEvents = eventsByDay.get(key) ?? [];
            const isToday = key === todayKey;
            return (
              <section
                className={`cal-day${isToday ? ' is-today' : ''}`}
                key={key}
                aria-label={`${dateKeyFullLabel(key)} 的日程`}
              >
                <header className="cal-day-head">
                  <div className="cal-day-label">
                    <span className="cal-day-weekday">{weekdayLabel(key)}</span>
                    <span className="cal-day-date">{key.slice(5).replace('-', '/')}</span>
                    {isToday ? <span className="cal-today-tag">今天</span> : null}
                  </div>
                  <button
                    type="button"
                    className="icon-btn cal-day-add"
                    aria-label={`在${dateKeyFullLabel(key)}新建日程`}
                    title="在这天新建日程"
                    onClick={() => openNew(key)}
                  >
                    <Icon name="plus" size={14} />
                  </button>
                </header>
                <div className="cal-day-body">
                  {dayEvents.length === 0 ? (
                    <span className="cal-day-empty">—</span>
                  ) : (
                    dayEvents.map((event) => {
                      const conflict = conflictIds.has(event.id);
                      const classes = [
                        'cal-event',
                        conflict ? 'is-conflict' : '',
                        event.trip_id ? 'is-trip' : '',
                        isAllDay(event) ? 'is-allday' : '',
                      ]
                        .filter(Boolean)
                        .join(' ');
                      return (
                        <button
                          type="button"
                          key={event.id}
                          className={classes}
                          title="点击编辑日程"
                          onClick={() => openEdit(event)}
                        >
                          <span className="cal-event-time">{eventRangeLabel(event)}</span>
                          <span className="cal-event-title">{event.title || '未命名日程'}</span>
                          {event.location ? (
                            <span className="cal-event-loc">
                              <Icon name="map" size={11} /> {event.location}
                            </span>
                          ) : null}
                          {conflict ? (
                            <span className="cal-event-conflict">
                              <Icon name="alert" size={11} /> 时间重叠
                            </span>
                          ) : null}
                          {event.trip_id ? <span className="cal-event-trip">来自行程</span> : null}
                        </button>
                      );
                    })
                  )}
                </div>
              </section>
            );
          })}
        </div>
      )}

      {modalOpen ? (
        <EventFormModal
          key={editing ? editing.id : `new-event-${initialDate}`}
          event={editing}
          initialDate={initialDate}
          saving={busy}
          error={formError}
          onClose={closeModal}
          onSubmit={(values) => void handleSave(values)}
          onDelete={(item) => void handleDelete(item)}
        />
      ) : null}
    </section>
  );
}
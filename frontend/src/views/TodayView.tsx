// 今日：简报 / 到点提醒 / 日程 / 到期·逾期·等待 / 待确认 change_set / 快速记录 + 收件箱建议。
import { useCallback, useEffect, useRef, useState } from 'react';
import { api, errorMessage } from '../api';
import type {
  CalendarEvent,
  Change,
  EventStreamState,
  InboxItem,
  MainView,
  NotifyFn,
  Reminder,
  Task,
  TodayData,
} from '../types';
import { isDataRefreshEvent, useServerEvent } from '../components/appBus';
import { ChangeCard } from '../components/ChangeCard';
import { SimpleMarkdown } from '../components/SimpleMarkdown';
import { Icon } from '../components/Icon';
import { Spinner } from '../components/common';
import {
  V06Chip,
  V06ClampText,
  V06Empty,
  V06Error,
  V06Loading,
  V06Notice,
} from '../components/v06';
import { clockLabel, dateKeyFullLabel, friendlyDateTime, relativeDateLabel, todayDateKey } from './date';
import { recurrenceLabel, taskKindLabel, taskKindTone, taskPriorityLabel } from './lifeLabels';

type NotifState = 'granted' | 'denied' | 'default' | 'unsupported';

function readNotificationPermission(): NotifState {
  if (typeof Notification === 'undefined') return 'unsupported';
  try {
    const permission = Notification.permission;
    return permission === 'granted' || permission === 'denied' ? permission : 'default';
  } catch {
    return 'unsupported';
  }
}

function safeHttpUrl(value?: string | null): string | null {
  const text = (value || '').trim();
  return /^https?:\/\//i.test(text) ? text : null;
}

function asArray<T>(value: unknown): T[] {
  return Array.isArray(value) ? (value as T[]) : [];
}

function normalizeToday(raw: TodayData | null | undefined): TodayData {
  const record: TodayData = raw && typeof raw === 'object' ? raw : {};
  const valid = <T extends object>(value: unknown): T[] =>
    asArray<T>(value).filter((item): item is T => Boolean(item && typeof item === 'object'));
  const events = valid<CalendarEvent>(record.events).sort((a, b) => (a.start_at ?? 0) - (b.start_at ?? 0));
  return {
    ...record,
    date: typeof record.date === 'string' && record.date ? record.date : todayDateKey(),
    timezone: typeof record.timezone === 'string' ? record.timezone : null,
    events,
    tasks_due: valid<Task>(record.tasks_due),
    tasks_overdue: valid<Task>(record.tasks_overdue),
    waiting: valid<Task>(record.waiting),
    reminders_due: valid<Reminder>(record.reminders_due),
    pending_changes: valid<Change>(record.pending_changes),
    brief: record.brief ?? null,
  };
}

function normalizeInbox(raw: { items?: InboxItem[] | null } | null | undefined): InboxItem[] {
  const list = raw && Array.isArray(raw.items) ? raw.items : [];
  return list
    .filter((item): item is InboxItem => Boolean(item && typeof item === 'object' && item.message && typeof item.message === 'object'))
    .map((item) => ({ message: item.message, changes: Array.isArray(item.changes) ? item.changes : [] }));
}

function reminderTime(reminder: Reminder): number {
  if (typeof reminder.next_fire_at === 'number' && reminder.next_fire_at > 0) return reminder.next_fire_at;
  return reminder.remind_at;
}

const BRIEF_LABELS: Record<string, string> = {
  events: '日程',
  tasks_due: '今日到期',
  tasks_overdue: '逾期',
  waiting: '我在等',
  pending_changes: '待确认',
  reminders: '提醒',
  completed: '本周完成',
  overdue: '逾期未完成',
  upcoming: '接下来',
  highlights: '重点',
  next_week: '下周重点',
};

function briefEntryText(value: unknown): string {
  if (typeof value === 'string') return value;
  if (typeof value === 'number') return String(value);
  if (value && typeof value === 'object') {
    const record = value as Record<string, unknown>;
    for (const key of ['title', 'text', 'content', 'name', 'label']) {
      const candidate = record[key];
      if (typeof candidate === 'string' && candidate.trim()) return candidate;
    }
    return '1 项';
  }
  return '';
}

function briefContentLines(content: unknown): string[] {
  if (!content || typeof content !== 'object' || Array.isArray(content)) return [];
  const lines: string[] = [];
  for (const [key, value] of Object.entries(content as Record<string, unknown>)) {
    const label = BRIEF_LABELS[key] ?? key;
    if (Array.isArray(value)) {
      if (value.length === 0) continue;
      lines.push(`${label}：${value.map(briefEntryText).filter(Boolean).join('；')}`);
    } else if (typeof value === 'number') {
      lines.push(`${label}：${value}`);
    } else if (typeof value === 'string' && value.trim()) {
      lines.push(`${label}：${value.trim()}`);
    }
  }
  return lines;
}

interface TaskLineProps {
  task: Task;
  overdue?: boolean;
  busy: boolean;
  onComplete: (task: Task) => void;
}

function TaskLine({ task, overdue = false, busy, onComplete }: TaskLineProps) {
  const kind = task.kind || 'task';
  const active = task.status !== 'done' && task.status !== 'cancelled';
  return (
    <li className={overdue ? 'today-task is-overdue' : 'today-task'}>
      <div className="today-task-main">
        <div className="today-task-titleline">
          {kind !== 'task' ? <V06Chip label={taskKindLabel(kind)} tone={taskKindTone(kind)} /> : null}
          <span className="today-task-title">{task.title || '未命名任务'}</span>
          {overdue ? <V06Chip label="已逾期" tone="danger" /> : null}
          {task.status === 'doing' ? <V06Chip label="进行中" tone="info" /> : null}
          {task.priority === 2 ? <V06Chip label={taskPriorityLabel(task.priority)} tone="warn" /> : null}
        </div>
        {task.detail ? <p className="today-task-detail">{task.detail}</p> : null}
        <div className="today-task-meta">
          {task.due_at ? (
            <span className={overdue ? 'is-danger-text' : undefined}>
              <Icon name="clock" size={12} /> {overdue ? '已逾期 · 截止 ' : '截止 '}
              {friendlyDateTime(task.due_at)}
            </span>
          ) : null}
          {task.counterparty ? <span>对方：{task.counterparty}</span> : null}
          {task.project ? <span>项目：{task.project}</span> : null}
        </div>
      </div>
      {active ? (
        <div className="today-task-actions">
          <button
            type="button"
            className="btn btn-soft btn-sm"
            disabled={busy}
            aria-label={`完成任务：${task.title}`}
            onClick={() => onComplete(task)}
          >
            {busy ? <Spinner size={13} /> : <Icon name="check" size={13} />}
            {busy ? '完成中…' : '完成'}
          </button>
        </div>
      ) : null}
    </li>
  );
}

interface TodayViewProps {
  notify: NotifyFn;
  eventState: EventStreamState;
  onNavigate: (view: MainView) => void;
  onOpenInbox: () => void;
  onInboxCount?: (count: number) => void;
  /** 今日主命令框的「交给助理」。 */
  onAskAssistant?: (text: string) => void;
  /** 顶部「记一笔」切换过来时自动聚焦命令框。 */
  focusCapture?: boolean;
  onFocusCaptureConsumed?: () => void;
}

const QUICK_PROMPTS: { label: string; text: string }[] = [
  { label: '今天有什么安排？', text: '今天有什么安排？' },
  { label: '设个提醒', text: '明天下午三点提醒我交报告' },
  { label: '规划周末', text: '这个周末带爸妈去成都，帮我规划一下' },
  { label: '找回忆', text: '上次答应老王什么？' },
];

export function TodayView({
  notify,
  eventState,
  onNavigate,
  onOpenInbox,
  onInboxCount,
  onAskAssistant,
  focusCapture = false,
  onFocusCaptureConsumed,
}: TodayViewProps) {
  const [today, setToday] = useState<TodayData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);

  const [inbox, setInbox] = useState<InboxItem[]>([]);
  const [inboxLoading, setInboxLoading] = useState(true);
  const [inboxError, setInboxError] = useState<string | null>(null);
  const [inboxNonce, setInboxNonce] = useState(0);

  const [notifState, setNotifState] = useState<NotifState>(() => readNotificationPermission());
  const [captureText, setCaptureText] = useState('');
  const [capturing, setCapturing] = useState(false);
  const [captureError, setCaptureError] = useState<string | null>(null);
  const [taskBusy, setTaskBusy] = useState<string | null>(null);
  const [reminderBusy, setReminderBusy] = useState<string | null>(null);
  const [briefBusy, setBriefBusy] = useState(false);
  const [briefError, setBriefError] = useState<string | null>(null);
  const [inboxItemBusy, setInboxItemBusy] = useState<string | null>(null);
  const [briefExpanded, setBriefExpanded] = useState(false);

  const reloadTimer = useRef<number | null>(null);
  const inboxTimer = useRef<number | null>(null);
  const captureTimer = useRef<number | null>(null);
  const captureRef = useRef<HTMLTextAreaElement | null>(null);
  const onInboxCountRef = useRef(onInboxCount);
  onInboxCountRef.current = onInboxCount;

  // 顶部「记一笔」切到今日时：聚焦命令框并滚到可见位置。
  useEffect(() => {
    if (!focusCapture) return;
    window.requestAnimationFrame(() => {
      captureRef.current?.focus();
      captureRef.current?.scrollIntoView({ block: 'center', behavior: 'smooth' });
    });
    onFocusCaptureConsumed?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusCapture]);
  const bumpToday = useCallback(() => setNonce((value) => value + 1), []);
  const bumpInbox = useCallback(() => setInboxNonce((value) => value + 1), []);

  const loadInbox = useCallback(async () => {
    try {
      const response = await api.getInbox('new', 30);
      const items = normalizeInbox(response);
      setInbox(items);
      setInboxError(null);
      onInboxCountRef.current?.(items.length);
    } catch (failure) {
      setInboxError(errorMessage(failure));
    } finally {
      setInboxLoading(false);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    void (async () => {
      try {
        const response = await api.getToday();
        if (cancelled) return;
        setToday(normalizeToday(response));
      } catch (failure) {
        if (!cancelled) setError(errorMessage(failure));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [nonce]);

  useEffect(() => {
    void loadInbox();
  }, [inboxNonce, loadInbox]);

  useServerEvent((event) => {
    const type = event.type;
    if (isDataRefreshEvent(type)) {
      if (reloadTimer.current !== null) window.clearTimeout(reloadTimer.current);
      reloadTimer.current = window.setTimeout(() => {
        reloadTimer.current = null;
        bumpToday();
      }, 180);
    }
    if (
      type === 'inbox_suggestions_ready' ||
      type === 'change_set_created' ||
      type === 'change_set_resolved' ||
      type === 'ui_refresh'
    ) {
      if (inboxTimer.current !== null) window.clearTimeout(inboxTimer.current);
      inboxTimer.current = window.setTimeout(() => {
        inboxTimer.current = null;
        bumpInbox();
      }, 220);
    }
  });

  // SSE 重连成功后补一次同步（首次挂载不重复触发）。
  const firstStateRef = useRef(true);
  useEffect(() => {
    if (firstStateRef.current) {
      firstStateRef.current = false;
      return;
    }
    bumpToday();
    bumpInbox();
  }, [eventState, bumpToday, bumpInbox]);

  // SSE 在线时 30 秒慢同步；断线时回退到 4 秒轮询。
  useEffect(() => {
    const delay = eventState === 'connected' ? 30000 : 4000;
    const timer = window.setInterval(() => {
      bumpToday();
      bumpInbox();
    }, delay);
    return () => window.clearInterval(timer);
  }, [eventState, bumpToday, bumpInbox]);

  useEffect(() => {
    return () => {
      if (reloadTimer.current !== null) window.clearTimeout(reloadTimer.current);
      if (inboxTimer.current !== null) window.clearTimeout(inboxTimer.current);
      if (captureTimer.current !== null) window.clearTimeout(captureTimer.current);
    };
  }, []);

  useEffect(() => {
    const sync = () => setNotifState(readNotificationPermission());
    window.addEventListener('focus', sync);
    return () => window.removeEventListener('focus', sync);
  }, []);

  const refreshAll = () => {
    bumpToday();
    bumpInbox();
  };

  const requestNotify = async () => {
    if (typeof Notification === 'undefined') {
      setNotifState('unsupported');
      notify('当前浏览器不支持桌面通知；到点仍会在页面内提示。', 'info');
      return;
    }
    try {
      const permission = await Notification.requestPermission();
      const next: NotifState = permission === 'granted' || permission === 'denied' ? permission : 'default';
      setNotifState(next);
      if (next === 'granted') notify('桌面通知已开启；请保持本页面打开。', 'success');
      else if (next === 'denied') notify('浏览器拒绝了通知权限；仍可在页面内看到提醒。', 'error');
      else notify('未获得通知权限；提醒仍会在页面内提示。', 'info');
    } catch {
      notify('请求通知权限失败，请检查浏览器设置。', 'error');
    }
  };

  const handleCompleteTask = async (task: Task) => {
    if (taskBusy) return;
    setTaskBusy(task.id);
    try {
      await api.completeTask(task.id);
      notify(`已完成：${task.title}`, 'success');
      bumpToday();
    } catch (failure) {
      notify(errorMessage(failure), 'error');
    } finally {
      setTaskBusy(null);
    }
  };

  const handleReminderAction = async (reminder: Reminder, kind: 'done' | 'snooze', minutes?: number) => {
    if (reminderBusy) return;
    setReminderBusy(reminder.id);
    try {
      if (kind === 'done') {
        await api.doneReminder(reminder.id);
        notify(`已完成提醒：「${reminder.text}」`, 'success');
      } else {
        const delayMinutes = minutes ?? 10;
        await api.snoozeReminder(reminder.id, { minutes: delayMinutes });
        notify(`已稍后 ${delayMinutes} 分钟提醒：${reminder.text}`, 'success');
      }
      bumpToday();
    } catch (failure) {
      notify(errorMessage(failure), 'error');
    } finally {
      setReminderBusy(null);
    }
  };

  const handleGenerateBrief = async () => {
    if (briefBusy) return;
    setBriefBusy(true);
    setBriefError(null);
    try {
      const response = await api.createBriefing({
        kind: 'daily',
        date: today?.date || todayDateKey(),
        force: true,
      });
      const created = response?.briefing;
      if (created) setToday((previous) => (previous ? { ...previous, brief: created } : previous));
      notify('今日简报已更新。', 'success');
      bumpToday();
    } catch (failure) {
      const message = errorMessage(failure);
      setBriefError(message);
      notify(message, 'error');
    } finally {
      setBriefBusy(false);
    }
  };

  const handleCapture = async () => {
    const text = captureText.trim();
    if (!text || capturing) return;
    setCapturing(true);
    setCaptureError(null);
    try {
      await api.captureInbox(text);
      setCaptureText('');
      notify('已记到收件箱，正在整理建议…', 'success');
      bumpInbox();
      if (captureTimer.current !== null) window.clearTimeout(captureTimer.current);
      captureTimer.current = window.setTimeout(() => {
        captureTimer.current = null;
        bumpInbox();
      }, 1600);
      bumpToday();
    } catch (failure) {
      const message = errorMessage(failure);
      setCaptureError(message);
      notify(message, 'error');
    } finally {
      setCapturing(false);
    }
  };

  const handleInboxState = async (item: InboxItem, action: 'keep' | 'archive') => {
    if (inboxItemBusy) return;
    setInboxItemBusy(item.message.id);
    try {
      if (action === 'keep') await api.keepInbox(item.message.id);
      else await api.archiveInbox(item.message.id);
      notify(action === 'keep' ? '已保留为笔记。' : '已归档该条记录。', 'success');
      bumpInbox();
      bumpToday();
    } catch (failure) {
      notify(errorMessage(failure), 'error');
    } finally {
      setInboxItemBusy(null);
    }
  };

  const handleAskAssistant = () => {
    const text = captureText.trim();
    if (!text) return;
    if (onAskAssistant) {
      onAskAssistant(text);
      setCaptureText('');
      setCaptureError(null);
    } else {
      notify('请从顶部打开「助理」再发送这句话。', 'info');
    }
  };

  const dateKey = today?.date || todayDateKey();
  const events = today?.events ?? [];
  const tasksDue = today?.tasks_due ?? [];
  const tasksOverdue = today?.tasks_overdue ?? [];
  const waiting = (today?.waiting ?? []).filter(
    (item) => !tasksDue.some((task) => task.id === item.id) && !tasksOverdue.some((task) => task.id === item.id),
  );
  const remindersDue = today?.reminders_due ?? [];
  const pendingChanges = (today?.pending_changes ?? []).filter(
    (change) => String(change.status ?? 'pending') === 'pending',
  );
  const brief = today?.brief ?? null;
  const briefObj = brief && typeof brief === 'object' ? brief : null;
  const briefMd = typeof brief === 'string' ? brief : briefObj?.md ?? '';
  const briefRaw = briefObj?.content ?? null;
  const briefText = typeof briefRaw === 'string' ? briefRaw.trim() : '';
  const briefLines = briefContentLines(briefRaw);
  const briefLabel = briefObj
    ? `${briefObj.kind === 'weekly' ? '周回顾' : '每日简报'}${briefObj.date_key ? ` · ${relativeDateLabel(briefObj.date_key)}` : ''}`
    : '';
  const taskTotal = tasksDue.length + tasksOverdue.length;
  const activeInbox = inbox.filter((item) => item.changes.length === 0 || item.changes.some((change) => String(change.status ?? 'pending') === 'pending'));
  const previewInbox = activeInbox.slice(0, 2);

  const nowSec = Math.floor(Date.now() / 1000);
  const hasUrgentReminder = remindersDue.some(
    (reminder) => Boolean(reminder.last_fired_at) || reminderTime(reminder) <= nowSec + 60,
  );
  const hasOpenToday =
    events.length + tasksDue.length + tasksOverdue.length + waiting.length + remindersDue.length + pendingChanges.length > 0;
  const briefPlain = (briefMd || briefText || briefLines.join(' '))
    .replace(/[#>*_`~-]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  const briefPreview = !hasOpenToday
    ? '今天没有日程、到期任务和待确认事项，轻松的一天。'
    : briefPlain.length > 170 ? `${briefPlain.slice(0, 170)}…` : briefPlain;
  const hourNow = new Date().getHours();
  const greeting = hourNow < 6 ? '夜深了' : hourNow < 12 ? '早上好' : hourNow < 14 ? '中午好' : hourNow < 18 ? '下午好' : '晚上好';

  return (
    <div className="v06-view today-view">
      <div className="v06-page">
        <header className="today-hero">
          <div className="today-hero-head">
            <div className="today-hero-text">
              <div className="today-eyebrow">
                {dateKeyFullLabel(dateKey)} · {today?.timezone || '本地时间'}
              </div>
              <h1 className="today-greeting">{greeting}，今天想记点什么？</h1>
              <p className="today-hero-sub">
                一句话交给助理：记任务、设提醒、排日程、查回忆或规划行程；也可以先丢进收件箱。
              </p>
            </div>
            <div className="today-hero-tools">
              <button type="button" className="btn btn-ghost btn-sm" onClick={refreshAll} aria-label="刷新今日">
                <Icon name="refresh" size={13} />
                刷新
              </button>
              {notifState === 'granted' ? (
                <span className="today-notify-state is-on" title="提醒到点时会弹出浏览器通知（页面需保持打开）。">
                  <Icon name="bell" size={13} />
                  桌面通知已开启
                </span>
              ) : notifState === 'default' ? (
                <button
                  type="button"
                  className="btn btn-ghost btn-sm today-notify-btn"
                  onClick={() => void requestNotify()}
                  title="授权后，提醒到点除了站内提示还会弹浏览器通知；页面需保持打开。"
                >
                  <Icon name="bell" size={13} />
                  开启桌面通知
                </button>
              ) : notifState === 'denied' ? (
                <span className="today-notify-state is-off" title="浏览器已禁用本站通知；可在浏览器地址栏的站点设置中改为允许。">
                  <Icon name="bell" size={13} />
                  浏览器通知被禁用
                </span>
              ) : (
                <span className="today-notify-state is-off" title="当前浏览器不支持桌面通知，提醒仍会在页面内提示。">
                  <Icon name="bell" size={13} />
                  不支持桌面通知
                </span>
              )}
            </div>
          </div>

          <form
            className="today-command"
            onSubmit={(event) => {
              event.preventDefault();
              handleAskAssistant();
            }}
          >
            <div className="today-command-field">
              <Icon name="sparkle" size={19} />
              <textarea
                ref={captureRef}
                className="today-command-input"
                rows={2}
                value={captureText}
                disabled={capturing}
                aria-label="对助理说或快速记录"
                placeholder="对助理说，或先记下一句话…"
                onChange={(event) => setCaptureText(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                    event.preventDefault();
                    handleAskAssistant();
                  }
                }}
              />
              <button
                type="submit"
                className="btn btn-primary today-command-send"
                disabled={!captureText.trim() || capturing}
                title="把这段话交给助理（Enter）"
              >
                <Icon name="send" size={14} />
                交给助理
              </button>
            </div>
            <div className="today-command-foot">
              <div className="today-command-prompts" aria-label="试试这样问">
                <span className="today-command-prompts-label">试试</span>
                {QUICK_PROMPTS.map((item) => (
                  <button
                    key={item.label}
                    type="button"
                    className="today-prompt-chip"
                    onClick={() => {
                      setCaptureText(item.text);
                      captureRef.current?.focus();
                    }}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
              <button
                type="button"
                className="btn btn-soft btn-sm today-inbox-submit"
                disabled={!captureText.trim() || capturing}
                onClick={() => void handleCapture()}
                title="先收原文到收件箱，后台提炼任务/提醒/记忆建议"
              >
                {capturing ? <Spinner size={13} /> : <Icon name="inbox" size={13} />}
                {capturing ? '记录中…' : '记到收件箱'}
              </button>
            </div>
            <p className="today-command-hint">
              Enter 交给助理 · Shift+Enter 换行 · 「记到收件箱」只收原文，稍后再给建议
            </p>
            {captureError ? (
              <V06Notice tone="error" onClose={() => setCaptureError(null)}>{captureError}</V06Notice>
            ) : null}
          </form>

          <div className="today-stats" aria-label="今日概览">
            <div className="today-stat">
              <span className="today-stat-label">今日日程</span>
              <strong className="today-stat-num">{events.length}</strong>
            </div>
            <div className={taskTotal > 0 ? 'today-stat is-warn' : 'today-stat'}>
              <span className="today-stat-label">待办任务</span>
              <strong className="today-stat-num">{taskTotal}</strong>
            </div>
            <div className="today-stat">
              <span className="today-stat-label">我在等</span>
              <strong className="today-stat-num">{(today?.waiting ?? []).length}</strong>
            </div>
            <div className={remindersDue.length > 0 ? 'today-stat is-warn' : 'today-stat'}>
              <span className="today-stat-label">今日提醒</span>
              <strong className="today-stat-num">{remindersDue.length}</strong>
            </div>
            <div className={pendingChanges.length > 0 ? 'today-stat is-warn' : 'today-stat'}>
              <span className="today-stat-label">待确认</span>
              <strong className="today-stat-num">{pendingChanges.length}</strong>
            </div>
          </div>
        </header>

        {error && today ? (
          <V06Notice tone="error" onClose={() => setError(null)}>
            <span>
              {error}{' '}
              <button type="button" className="v06-linkbtn" onClick={refreshAll}>
                重试
              </button>
            </span>
          </V06Notice>
        ) : null}

        {!today ? (
          loading ? (
            <V06Loading label="正在加载今日…" />
          ) : (
            <V06Error message={error || '无法加载今日数据'} onRetry={refreshAll} />
          )
        ) : (
          <>

            {remindersDue.length > 0 ? (
              <section className="v06-card today-reminders" aria-label="今日提醒">
                <div className="v06-card-head">
                  <h2 className="v06-card-title">
                    <span className="today-due-pulse" aria-hidden="true">
                      <Icon name="bell" size={15} />
                    </span>
                    {hasUrgentReminder ? '到点提醒' : '今日提醒'}
                  </h2>
                  <div className="v06-card-head-actions">
                    <span className="v06-card-meta">
                      {hasUrgentReminder ? '到点了，先处理一下' : '今天稍后；到点会在这里提示'}
                    </span>
                    <span className="v06-card-count">{remindersDue.length}</span>
                  </div>
                </div>
                <div className="v06-card-body">
                  <ul className="today-reminder-list">
                    {remindersDue.map((reminder) => {
                      const busy = reminderBusy === reminder.id;
                      return (
                        <li className="today-reminder" key={reminder.id}>
                          <span className="today-reminder-icon" aria-hidden="true">
                            <Icon name="bell" size={16} />
                          </span>
                          <div className="today-reminder-main">
                            <div className="today-reminder-text">{reminder.text || '提醒'}</div>
                            <div className="today-reminder-meta">
                              <span>{friendlyDateTime(reminderTime(reminder))}</span>
                              {reminder.recurrence_rule ? (
                                <V06Chip label={recurrenceLabel(reminder.recurrence_rule)} tone="info" />
                              ) : null}
                              {reminder.task_id ? <span>关联任务</span> : null}
                              {reminder.last_fired_at ? <span>已触发</span> : null}
                            </div>
                          </div>
                          <div className="today-reminder-actions">
                            <button
                              type="button"
                              className="btn btn-primary btn-sm"
                              disabled={busy || reminderBusy !== null}
                              onClick={() => void handleReminderAction(reminder, 'done')}
                            >
                              {busy ? <Spinner size={13} /> : <Icon name="check" size={13} />}
                              完成
                            </button>
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              disabled={busy || reminderBusy !== null}
                              onClick={() => void handleReminderAction(reminder, 'snooze', 10)}
                            >
                              稍后 10 分钟
                            </button>
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              disabled={busy || reminderBusy !== null}
                              onClick={() => void handleReminderAction(reminder, 'snooze', 60)}
                            >
                              1 小时
                            </button>
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                </div>
              </section>
            ) : null}


            {pendingChanges.length > 0 ? (
              <>
            <section className="v06-card today-pending" aria-label="待确认变更">
              <div className="v06-card-head">
                <h2 className="v06-card-title">
                  <Icon name="shield" size={15} />
                  待确认
                </h2>
                <span className="v06-card-count">{pendingChanges.length}</span>
              </div>
              <div className="v06-card-body">
                {pendingChanges.length === 0 ? (
                  <V06Empty
                    compact
                    icon="check"
                    title="没有待确认的变更"
                    description="收件箱建议和助理提出的修改会先出现在这里，确认后才会写入。"
                  />
                ) : (
                  <div className="chg-list">
                    {pendingChanges.map((change) => (
                      <ChangeCard
                        key={change.id}
                        change={change}
                        notify={notify}
                        onChanged={() => {
                          bumpToday();
                          bumpInbox();
                        }}
                      />
                    ))}
                  </div>
                )}
              </div>
            </section>
              </>
            ) : null}

            {activeInbox.length > 0 || inboxError || (inboxLoading && inbox.length === 0) ? (
              <>
            <section className="v06-card today-inbox" aria-label="收件箱建议">
              <div className="v06-card-head">
                <h2 className="v06-card-title">
                  <Icon name="inbox" size={15} />
                  收件箱建议
                </h2>
                <div className="v06-card-head-actions">
                  {activeInbox.length > 0 ? <span className="v06-card-count">{activeInbox.length}</span> : null}
                  <button type="button" className="v06-linkbtn" onClick={onOpenInbox}>
                    查看全部收件箱
                    <Icon name="chevron" size={12} />
                  </button>
                </div>
              </div>
              <div className="v06-card-body">
                {inboxError ? (
                  <V06Notice tone="error" onClose={() => setInboxError(null)}>
                    <span>
                      收件箱加载失败：{inboxError}{' '}
                      <button type="button" className="v06-linkbtn" onClick={() => bumpInbox()}>
                        重试
                      </button>
                    </span>
                  </V06Notice>
                ) : null}
                {inboxLoading && inbox.length === 0 ? (
                  <V06Loading label="正在读取收件箱…" />
                ) : activeInbox.length === 0 ? (
                  <V06Empty
                    compact
                    icon="inbox"
                    title="收件箱是空的"
                    description="在上面写一句，原文会先进入收件箱；有把握的建议需要你确认后才会写入。"
                  />
                ) : (
                  <div className="today-inbox-list">
                    {previewInbox.map((item) => {
                      const message = item.message;
                      const text = (message.text || '').trim();
                      const href = safeHttpUrl(message.source_url);
                      const busy = inboxItemBusy === message.id;
                      const pendingForItem = item.changes.filter((change) => String(change.status ?? 'pending') === 'pending');
                      const pendingCount = pendingForItem.length;
                      return (
                        <article className="inbox-item today-inbox-item" key={message.id}>
                          <div className="inbox-item-head">
                            <span className="inbox-item-time">
                              <Icon name="clock" size={12} /> {friendlyDateTime(message.created_at)}
                            </span>
                            {pendingCount > 0 ? (
                              <V06Chip label={`${pendingCount} 条待确认`} tone="warn" />
                            ) : null}
                          </div>
                          {text ? (
                            <p className="inbox-item-text">
                              <V06ClampText text={text} limit={260} />
                            </p>
                          ) : (
                            <p className="inbox-item-text v06-muted">（无文字内容）</p>
                          )}
                          {href ? (
                            <a className="inbox-source-link" href={href} target="_blank" rel="noopener noreferrer">
                              <Icon name="link" size={12} /> {message.source_title || href}
                            </a>
                          ) : null}
                          {(message.attachments ?? []).length > 0 ? (
                            <div className="inbox-item-files">
                              {(message.attachments ?? []).map((attachment) => (
                                <span className="inbox-file-chip" key={attachment.id}>
                                  <Icon name={attachment.mime?.startsWith('image/') ? 'image' : 'file'} size={12} />
                                  {attachment.filename}
                                </span>
                              ))}
                            </div>
                          ) : null}
                          {pendingForItem.length > 0 ? (
                            <div className="chg-list inbox-changes">
                              {pendingForItem.map((change) => (
                                <ChangeCard
                                  key={change.id}
                                  change={change}
                                  notify={notify}
                                  compact
                                  onChanged={() => {
                                    bumpInbox();
                                    bumpToday();
                                  }}
                                />
                              ))}
                            </div>
                          ) : (
                            <p className="v06-muted inbox-no-suggestion">
                              {item.changes.length > 0 ? '这条记录的建议已处理；到「记录 → 收件箱」可查看历史。' : '还没有建议：可能仍在后台整理，稍后会自动刷新。'}
                            </p>
                          )}
                          <div className="inbox-item-actions">
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              disabled={busy}
                              onClick={() => void handleInboxState(item, 'keep')}
                            >
                              <Icon name="note" size={13} />
                              保留为笔记
                            </button>
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              disabled={busy}
                              onClick={() => void handleInboxState(item, 'archive')}
                            >
                              <Icon name="inbox" size={13} />
                              归档
                            </button>
                            {busy ? <Spinner size={13} /> : null}
                          </div>
                        </article>
                      );
                    })}
                    {activeInbox.length > previewInbox.length ? (
                      <button type="button" className="btn btn-ghost btn-sm today-inbox-more" onClick={onOpenInbox}>
                        还有 {activeInbox.length - previewInbox.length} 条待处理，去收件箱查看
                        <Icon name="chevron" size={12} />
                      </button>
                    ) : null}
                  </div>
                )}
              </div>
            </section>
              </>
            ) : null}

            <div className="today-columns">
              <section className="v06-card today-events" aria-label="今日日程">
                <div className="v06-card-head">
                  <h2 className="v06-card-title">
                    <Icon name="calendar" size={15} />
                    今日日程
                  </h2>
                  <div className="v06-card-head-actions">
                    <span className="v06-card-count">{events.length}</span>
                    <button type="button" className="v06-linkbtn" onClick={() => onNavigate('arrangement')}>
                      安排
                      <Icon name="chevron" size={12} />
                    </button>
                  </div>
                </div>
                <div className="v06-card-body">
                  {events.length === 0 ? (
                    <V06Empty compact icon="calendar" title="今天没有日程" description="到「安排 → 日程」新建，或让助理帮你加一条。" />
                  ) : (
                    <ul className="today-event-list">
                      {events.map((event) => {
                        const allDay = event.all_day === true || event.all_day === 1;
                        const range = allDay ? '全天' : `${clockLabel(event.start_at)}–${clockLabel(event.end_at)}`;
                        return (
                          <li className="today-event" key={event.id}>
                            <span className="today-event-time">{range}</span>
                            <div className="today-event-main">
                              <div className="today-event-title">{event.title || '未命名日程'}</div>
                              <div className="today-event-meta">
                                {event.location ? (
                                  <span>
                                    <Icon name="map" size={12} /> {event.location}
                                  </span>
                                ) : null}
                                {event.trip_id ? <V06Chip label="行程" tone="accent" /> : null}
                                {event.notes ? <span className="today-event-notes">{event.notes}</span> : null}
                              </div>
                            </div>
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </div>
              </section>

              <section className="v06-card today-tasks" aria-label="今日任务与承诺">
                <div className="v06-card-head">
                  <h2 className="v06-card-title">
                    <Icon name="flag" size={15} />
                    任务与承诺
                  </h2>
                  <div className="v06-card-head-actions">
                    {taskTotal + waiting.length > 0 ? (
                      <span className="v06-card-count">{taskTotal + waiting.length}</span>
                    ) : null}
                    <button type="button" className="v06-linkbtn" onClick={() => onNavigate('arrangement')}>
                      安排
                      <Icon name="chevron" size={12} />
                    </button>
                  </div>
                </div>
                <div className="v06-card-body">
                  {tasksOverdue.length > 0 ? (
                    <div className="today-task-group is-overdue">
                      <div className="today-subhead is-danger">
                        <Icon name="alert" size={13} />
                        已逾期
                        <span className="today-subhead-count">{tasksOverdue.length}</span>
                      </div>
                      <ul className="today-task-list">
                        {tasksOverdue.map((task) => (
                          <TaskLine
                            key={task.id}
                            task={task}
                            overdue
                            busy={taskBusy === task.id}
                            onComplete={(item) => void handleCompleteTask(item)}
                          />
                        ))}
                      </ul>
                    </div>
                  ) : null}
                  <div className="today-task-group">
                    {tasksOverdue.length > 0 ? (
                      <div className="today-subhead">
                        <Icon name="clock" size={13} />
                        今日到期
                        <span className="today-subhead-count">{tasksDue.length}</span>
                      </div>
                    ) : null}
                    {tasksDue.length === 0 ? (
                      tasksOverdue.length === 0 ? (
                        <V06Empty compact icon="check" title="今天没有到期的任务" description="在「安排 → 任务」新建，或让助理帮你记一条。" />
                      ) : (
                        <p className="v06-muted today-no-due">今天没有其他到期的任务。</p>
                      )
                    ) : (
                      <ul className="today-task-list">
                        {tasksDue.map((task) => (
                          <TaskLine
                            key={task.id}
                            task={task}
                            busy={taskBusy === task.id}
                            onComplete={(item) => void handleCompleteTask(item)}
                          />
                        ))}
                      </ul>
                    )}
                  </div>
                  {waiting.length > 0 ? (
                    <div className="today-task-group">
                      <div className="today-subhead">
                        <Icon name="clock" size={13} />
                        我在等
                        <span className="today-subhead-count">{waiting.length}</span>
                      </div>
                      <ul className="today-task-list">
                        {waiting.map((task) => (
                          <TaskLine
                            key={task.id}
                            task={task}
                            busy={taskBusy === task.id}
                            onComplete={(item) => void handleCompleteTask(item)}
                          />
                        ))}
                      </ul>
                    </div>
                  ) : null}
                </div>
              </section>
            </div>


            <section className="v06-card today-brief today-brief-compact" aria-label="今日简报">
              <div className="v06-card-head">
                <h2 className="v06-card-title">
                  <Icon name="sparkle" size={15} />
                  今日简报
                  {briefLabel ? <span className="v06-card-meta today-brief-label">{briefLabel}</span> : null}
                </h2>
                <div className="v06-card-head-actions">
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    aria-expanded={briefExpanded}
                    onClick={() => setBriefExpanded((value) => !value)}
                  >
                    {briefExpanded ? '收起' : '展开简报'}
                    <Icon name="chevron" size={12} className={briefExpanded ? 'today-chevron-up' : undefined} />
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    disabled={briefBusy}
                    onClick={() => void handleGenerateBrief()}
                  >
                    {briefBusy ? <Spinner size={13} /> : <Icon name="refresh" size={13} />}
                    {brief ? '重新生成' : '生成简报'}
                  </button>
                </div>
              </div>
              {briefExpanded ? (
                <div className="v06-card-body">
                  {briefError ? (
                    <V06Notice tone="error" onClose={() => setBriefError(null)}>{briefError}</V06Notice>
                  ) : null}
                  {briefMd ? (
                    <SimpleMarkdown text={briefMd} />
                  ) : briefText ? (
                    <p className="today-brief-text">{briefText}</p>
                  ) : briefLines.length > 0 ? (
                    <ul className="today-brief-lines">
                      {briefLines.map((line) => (
                        <li key={line}>{line}</li>
                      ))}
                    </ul>
                  ) : brief ? (
                    <p className="v06-muted">简报已生成，但没有可展示的正文。</p>
                  ) : (
                    <V06Empty compact icon="sparkle" title="今天的简报还没生成" description="点右上角「生成简报」，按今日日程、到期任务与待确认事项汇总。" />
                  )}
                </div>
              ) : (
                <div className="today-brief-preview">
                  {briefError ? <span className="is-danger-text">{briefError}</span> : <p>{briefPreview}</p>}
                </div>
              )}
            </section>

          </>
        )}
      </div>
    </div>
  );
}

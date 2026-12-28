import { useEffect, useRef, useState } from 'react';
import { api, downloadExportFile, errorMessage } from './api';
import type {
  AiDocumentMeta,
  AppConfig,
  ArrangementTab,
  ChatMessage,
  CreateSessionPayload,
  DocumentPreview,
  EventStreamState,
  LlmSettings,
  MainView,
  MessageLabel,
  MinutesResponse,
  NotifyFn,
  RecordsTab,
  ServerEvent,
  Session,
  SummaryJob,
  SummaryProgressInfo,
  SummaryRetryInfo,
} from './types';
import { formatDateTime, sessionStatusMeta } from './lib/format';
import { normalizeLabels } from './lib/labels';
import { normalizeMessageList, sameMessageList, sortMessages, withMessage } from './lib/messages';
import { TopBar } from './components/TopBar';
import { MobileBridge } from './components/MobileBridge';
import { Timeline } from './components/Timeline';
import { Composer } from './components/Composer';
import { SummaryPanel } from './components/SummaryPanel';
import { HistoryDrawer } from './components/HistoryDrawer';
import { LlmSettingsModal } from './components/LlmSettingsModal';
import { AiPreviewModal } from './components/AiPreviewModal';
import { Icon } from './components/Icon';
import { Modal, Spinner, StatusBadge } from './components/common';
import { emitServerEvent, requestAppRefresh } from './components/appBus';
import { AssistantDrawer } from './components/AssistantDrawer';
import { TodayView } from './views/TodayView';
import { ArrangementView } from './views/ArrangementView';
import { RecallView } from './views/RecallView';
import { InboxPanel } from './views/InboxPanel';
import { TripView } from './views/TripView';

interface WorkspaceProps {
  config: AppConfig;
  notify: NotifyFn;
}

const MIN_SUMMARY_RECORDS = 3;

const MAIN_VIEWS: MainView[] = ['today', 'arrangement', 'trip', 'records', 'recall'];

function readViewFromHash(): MainView {
  const raw = (typeof window !== 'undefined' ? window.location.hash : '').replace(/^#\/?/, '').split(/[?&]/)[0];
  return (MAIN_VIEWS as string[]).includes(raw) ? (raw as MainView) : 'today';
}

/** reminder_due 的浏览器通知：已授权直接弹；未决定时尝试请求一次；不可用则静默（站内 toast 仍在）。 */
function showBrowserNotification(text: string, reminderId: string): void {
  if (typeof Notification === 'undefined') return;
  try {
    const title = 'WhimNote 提醒';
    const options: NotificationOptions = {
      body: text,
      tag: reminderId ? `whimnote-reminder-${reminderId}` : 'whimnote-reminder',
    };
    if (Notification.permission === 'granted') {
      new Notification(title, options);
      return;
    }
    if (Notification.permission === 'default') {
      void Notification.requestPermission()
        .then((permission) => {
          if (permission === 'granted') new Notification(title, options);
        })
        .catch(() => undefined);
    }
  } catch {
    // 个浏览器 / 环境不支持通知时静默降级。
  }
}

function asNumber(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
}

function normalizeSummaryJob(raw: SummaryJob | null | undefined): SummaryJob | null {
  if (!raw || typeof raw !== 'object') return null;
  return {
    id: typeof raw.id === 'string' ? raw.id : '',
    status: typeof raw.status === 'string' ? raw.status : '',
    attempts: asNumber(raw.attempts),
    max_attempts: asNumber(raw.max_attempts),
    scheduled_at: typeof raw.scheduled_at === 'number' ? raw.scheduled_at : null,
    last_error: typeof raw.last_error === 'string' ? raw.last_error : null,
  };
}

function normalizeMinutes(response: MinutesResponse | null | undefined): MinutesResponse {
  const versions = response && Array.isArray(response.versions) ? response.versions : [];
  return {
    session_status: response?.session_status ?? 'active',
    head_seq: typeof response?.head_seq === 'number' ? response.head_seq : 0,
    auto_summary_seconds:
      typeof response?.auto_summary_seconds === 'number' ? response.auto_summary_seconds : 0,
    summarizing: Boolean(response?.summarizing),
    summary_job_status: response?.summary_job_status ?? null,
    summary_job: normalizeSummaryJob(response?.summary_job),
    minutes: response?.minutes ?? null,
    artifact: response?.artifact ?? null,
    versions,
  };
}

function sameMinutesData(a: MinutesResponse | null, b: MinutesResponse): boolean {
  if (!a) return false;
  return (
    a.session_status === b.session_status &&
    a.head_seq === b.head_seq &&
    a.auto_summary_seconds === b.auto_summary_seconds &&
    Boolean(a.summarizing) === Boolean(b.summarizing) &&
    (a.summary_job_status ?? null) === (b.summary_job_status ?? null) &&
    (a.minutes?.id ?? null) === (b.minutes?.id ?? null) &&
    (a.minutes?.status ?? null) === (b.minutes?.status ?? null) &&
    (a.artifact?.id ?? null) === (b.artifact?.id ?? null) &&
    (a.artifact?.version ?? null) === (b.artifact?.version ?? null) &&
    (a.artifact?.status ?? null) === (b.artifact?.status ?? null) &&
    (a.artifact?.covered_to_seq ?? null) === (b.artifact?.covered_to_seq ?? null) &&
    (a.artifact?.covered_from_seq ?? null) === (b.artifact?.covered_from_seq ?? null) &&
    (a.artifact?.parent_id ?? null) === (b.artifact?.parent_id ?? null) &&
    JSON.stringify(a.summary_job ?? null) === JSON.stringify(b.summary_job ?? null)
  );
}

interface SessionPatch {
  head_seq?: number;
  last_covered_seq?: number;
  draft_version?: number;
  auto_summary_seconds?: number;
}

function patchSession(current: Session, patch: SessionPatch): Session {
  let changed = false;
  const merged: Session = { ...current };
  for (const key of Object.keys(patch) as (keyof SessionPatch)[]) {
    const value = patch[key];
    if (value === undefined) continue;
    if (merged[key] !== value) {
      changed = true;
      (merged as unknown as Record<string, unknown>)[key] = value;
    }
  }
  return changed ? merged : current;
}

function upsertSession(list: Session[], session: Session): Session[] {
  const index = list.findIndex((item) => item.id === session.id);
  if (index < 0) return [session, ...list];
  const next = [...list];
  next[index] = session;
  return next;
}

function buildBannerMeta(session: Session): string {
  const start = session.started_at ?? session.created_at;
  let meta: string;
  if (session.status === 'archived') {
    meta = session.archived_at ? `归档于 ${formatDateTime(session.archived_at)}` : '已归档';
  } else if (session.status === 'discarded') {
    meta = '已丢弃';
  } else {
    meta = `开始于 ${formatDateTime(start)}`;
  }
  if (session.head_seq > 0) meta += ` · 共 ${session.head_seq} 条`;
  return meta;
}

interface NewSessionModalProps {
  title: string;
  context: string;
  continueFrom: string;
  inheritOptions: Session[];
  archivingTitle: string | null;
  creating: boolean;
  onTitleChange: (value: string) => void;
  onContextChange: (value: string) => void;
  onContinueFromChange: (value: string) => void;
  onCancel: () => void;
  onConfirm: () => void;
}

function NewSessionModal({
  title,
  context,
  continueFrom,
  inheritOptions,
  archivingTitle,
  creating,
  onTitleChange,
  onContextChange,
  onContinueFromChange,
  onCancel,
  onConfirm,
}: NewSessionModalProps) {
  const archiving = archivingTitle !== null;
  return (
    <Modal
      title={archiving ? '新建纪要' : '开始记录'}
      description={
        archiving
          ? '新建后，当前纪要会自动归档；内容保留，可随时在历史会话中查看和导出。'
          : '给这次纪要起个标题，也可以直接使用默认标题。'
      }
      closable={!creating}
      onClose={onCancel}
      footer={
        <>
          <button type="button" className="btn btn-ghost" onClick={onCancel} disabled={creating}>
            取消
          </button>
          <button type="button" className="btn btn-primary" onClick={onConfirm} disabled={creating}>
            {creating ? (
              <>
                <Spinner size={14} />
                创建中…
              </>
            ) : (
              <>
                <Icon name={archiving ? 'history' : 'plus'} size={14} />
                {archiving ? '新建并归档当前' : '开始记录'}
              </>
            )}
          </button>
        </>
      }
    >
      {archiving && (
        <div className="new-session-warning" role="note">
          <Icon name="history" size={14} />
          <span>当前「{archivingTitle}」将归档，内容保留、可随时导出。</span>
        </div>
      )}
      <form
        className="modal-form"
        onSubmit={(event) => {
          event.preventDefault();
          if (!creating) onConfirm();
        }}
      >
        <label className="field-label" htmlFor="session-title">
          纪要标题
        </label>
        <input
          id="session-title"
          className="input"
          value={title}
          autoFocus
          maxLength={120}
          disabled={creating}
          placeholder="未命名纪要"
          onChange={(event) => onTitleChange(event.target.value)}
        />

        <label className="field-label field-label-spaced" htmlFor="session-continue-from">
          继承上一场（可选）
        </label>
        <select
          id="session-continue-from"
          className="input select modal-select"
          value={continueFrom}
          disabled={creating}
          onChange={(event) => onContinueFromChange(event.target.value)}
        >
          <option value="">不继承，全新开始</option>
          {inheritOptions.map((item) => (
            <option key={item.id} value={item.id}>
              {item.title || '未命名纪要'} · {formatDateTime(item.created_at)}
              {item.status === 'active' ? '（当前）' : ''}
            </option>
          ))}
        </select>
        <p className="modal-hint">
          {inheritOptions.length > 0
            ? '选择一份已有总结的纪要后，会把它的要点作为本场背景的一部分（与上方背景合并），不会复制旧记录；归档的旧纪要仍可用于继承。'
            : '暂无可继承的纪要：至少生成过一次总结的会话才会出现在这里。'}
        </p>

        <label className="field-label field-label-spaced" htmlFor="session-context">
          背景 / 主题（可选）
        </label>
        <textarea
          id="session-context"
          className="textarea modal-textarea"
          rows={3}
          maxLength={2000}
          value={context}
          disabled={creating}
          placeholder="例如：产品方案评审，重点关注范围、风险与待办，忽略闲聊。"
          onChange={(event) => onContextChange(event.target.value)}
        />
        <p className="modal-hint">
          背景只用于引导总结方向，不会被当作已发生的事实；之后每条总结都会参考它。开始后发送的文字、图片和文件会归入此会话。
        </p>
        <button type="submit" className="visually-hidden" tabIndex={-1} aria-hidden="true">
          确认
        </button>
      </form>
    </Modal>
  );
}

export function Workspace({ config, notify }: WorkspaceProps) {
  const [appConfig, setAppConfig] = useState<AppConfig>(config);
  const [booting, setBooting] = useState(true);
  const [bootError, setBootError] = useState<string | null>(null);
  const [bootNonce, setBootNonce] = useState(0);

  const [sessions, setSessions] = useState<Session[]>([]);
  const [sessionsLoading, setSessionsLoading] = useState(false);
  const [sessionsError, setSessionsError] = useState<string | null>(null);

  const [session, setSession] = useState<Session | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [timelineLoading, setTimelineLoading] = useState(true);
  const [timelineError, setTimelineError] = useState<string | null>(null);
  const [timelineNonce, setTimelineNonce] = useState(0);

  const [minutesData, setMinutesData] = useState<MinutesResponse | null>(null);
  const [minutesLoading, setMinutesLoading] = useState(false);
  const [minutesError, setMinutesError] = useState<string | null>(null);
  const [minutesNonce, setMinutesNonce] = useState(0);
  const [preview, setPreview] = useState<DocumentPreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewNonce, setPreviewNonce] = useState(0);

  const [startOpen, setStartOpen] = useState(false);
  const [startTitle, setStartTitle] = useState('');
  const [startContext, setStartContext] = useState('');
  const [startContinueFrom, setStartContinueFrom] = useState('');
  const [creating, setCreating] = useState(false);

  const [refreshing, setRefreshing] = useState(false);
  const [savingConfig, setSavingConfig] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [aiOpen, setAiOpen] = useState(false);
  const [aiLoading, setAiLoading] = useState(false);
  const [aiError, setAiError] = useState<string | null>(null);
  const [aiHtml, setAiHtml] = useState<string | null>(null);
  const [aiMeta, setAiMeta] = useState<AiDocumentMeta | null>(null);
  const [aiFilename, setAiFilename] = useState<string | null>(null);
  const [aiDownloading, setAiDownloading] = useState(false);
  const aiRequestId = useRef(0);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);

  // v0.6：SPA 主视图 / 记录子 tab / 安排 tab / 全局助理抽屉 / 收件箱角标 / 提醒去重。
  const [view, setView] = useState<MainView>(() => readViewFromHash());
  const [recordsTab, setRecordsTab] = useState<RecordsTab>('minutes');
  const [arrangementTab, setArrangementTab] = useState<ArrangementTab>('tasks');
  const [assistantOpen, setAssistantOpen] = useState(false);
  const [assistantSeed, setAssistantSeed] = useState('');
  const [focusCapture, setFocusCapture] = useState(false);
  const [inboxCount, setInboxCount] = useState(0);
  const reminderSeenRef = useRef<Set<string>>(new Set());

  // v0.5：SSE 连接状态、总结重试/进度、JSONL 备份与继承。
  const [eventState, setEventState] = useState<EventStreamState>('connecting');
  const [showSseHint, setShowSseHint] = useState(false);
  const [summaryRetry, setSummaryRetry] = useState<SummaryRetryInfo | null>(null);
  const [summaryProgress, setSummaryProgress] = useState<SummaryProgressInfo | null>(null);
  const [backingUp, setBackingUp] = useState(false);
  const [importingActions, setImportingActions] = useState(false);

  const sessionRef = useRef<Session | null>(null);
  const eventHandlerRef = useRef<(event: ServerEvent) => void>(() => {});
  const messageRefreshTimerRef = useRef<number | null>(null);
  const sessionsRefreshTimerRef = useRef<number | null>(null);
  const previewRefreshTimerRef = useRef<number | null>(null);

  useEffect(() => {
    setAppConfig(config);
  }, [config]);

  // 主视图切换：更新 state + hash（可刷新/收藏直达；不新增路由库）。
  const changeView = (next: MainView) => {
    setView(next);
    if (typeof window !== 'undefined' && window.location.hash !== `#${next}`) {
      try {
        window.history.pushState(null, '', `#${next}`);
      } catch {
        // file:// 或受限环境下忽略 history 错误，仅做内存态切换。
      }
    }
  };
  const openRecordsTab = (tab: RecordsTab) => {
    setRecordsTab(tab);
    changeView('records');
  };
  // 顶部「记一笔」：切到今日并聚焦主命令框。
  const handleQuickCapture = () => {
    setFocusCapture(true);
    changeView('today');
  };
  // 今日主命令框的「交给助理」：打开抽屉并带入文本（新对话，不自动发送）。
  const handleAskAssistant = (text: string) => {
    setAssistantSeed(text);
    setAssistantOpen(true);
  };

  useEffect(() => {
    const handleHash = () => setView(readViewFromHash());
    window.addEventListener('hashchange', handleHash);
    window.addEventListener('popstate', handleHash);
    return () => {
      window.removeEventListener('hashchange', handleHash);
      window.removeEventListener('popstate', handleHash);
    };
  }, []);

  // Ctrl+K / Cmd+K 开关全局助理；弹窗在最上层时不抢按键。
  useEffect(() => {
    const handleKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'k') {
        if (document.querySelector('.modal-backdrop')) return;
        event.preventDefault();
        setAssistantOpen((value) => !value);
      }
    };
    window.addEventListener('keydown', handleKey);
    return () => window.removeEventListener('keydown', handleKey);
  }, []);

  const applyMinutesResponse = (response: MinutesResponse, sessionId: string) => {
    const next = normalizeMinutes(response);
    setMinutesData((previous) => (previous && sameMinutesData(previous, next) ? previous : next));
    const patch: SessionPatch = {
      head_seq: next.head_seq,
      auto_summary_seconds: next.auto_summary_seconds,
    };
    setSession((previous) => (previous && previous.id === sessionId ? patchSession(previous, patch) : previous));
    setSessions((previous) => {
      if (!previous.some((item) => item.id === sessionId)) return previous;
      let changed = false;
      const nextList = previous.map((item) => {
        if (item.id !== sessionId) return item;
        const merged = patchSession(item, patch);
        if (merged !== item) changed = true;
        return merged;
      });
      return changed ? nextList : previous;
    });
  };

useEffect(() => {
    sessionRef.current = session;
  }, [session]);

  // 根据当前会话重新拉取消息；切换会话后送达的旧响应会被丢弃。
  const reloadMessagesFor = async (targetSessionId: string | null) => {
    try {
      const response = await api.listMessages(targetSessionId ?? undefined);
      if ((sessionRef.current?.id ?? null) !== targetSessionId) return;
      const next = sortMessages(normalizeMessageList(response), targetSessionId !== null);
      setMessages((previous) => (sameMessageList(previous, next) ? previous : next));
    } catch {
      // 刷新失败时保留上一版；兜底轮询 / 下一次事件会再试。
    }
  };

  const syncSessionsFromServer = async (): Promise<Session[]> => {
    const response = await api.listSessions();
    const items = Array.isArray(response?.items) ? response.items : [];
    setSessions(items);
    setSession((previous) => {
      if (!previous) return previous;
      return items.find((item) => item.id === previous.id) ?? previous;
    });
    return items;
  };

  const scheduleMessageRefresh = () => {
    if (messageRefreshTimerRef.current !== null) {
      window.clearTimeout(messageRefreshTimerRef.current);
    }
    messageRefreshTimerRef.current = window.setTimeout(() => {
      messageRefreshTimerRef.current = null;
      void reloadMessagesFor(sessionRef.current?.id ?? null);
    }, 120);
  };

  const schedulePreviewRefresh = () => {
    if (previewRefreshTimerRef.current !== null) {
      window.clearTimeout(previewRefreshTimerRef.current);
    }
    previewRefreshTimerRef.current = window.setTimeout(() => {
      previewRefreshTimerRef.current = null;
      setPreviewNonce((value) => value + 1);
    }, 180);
  };

  const scheduleSessionsRefresh = () => {
    if (sessionsRefreshTimerRef.current !== null) return;
    sessionsRefreshTimerRef.current = window.setTimeout(() => {
      sessionsRefreshTimerRef.current = null;
      void (async () => {
        try {
          await syncSessionsFromServer();
        } catch {
          // 保留当前列表，下一次事件或手动刷新会再同步。
        }
      })();
    }, 250);
  };

  // SSE 事件分发：按当前会话过滤消息类事件；会话类事件刷新列表。
  const handleServerEvent = (event: ServerEvent) => {
    const currentId = sessionRef.current?.id ?? null;
    const data = event.data ?? {};
    // 广播给 v0.6 视图 / 助理抽屉（它们各自按需订阅，不再各建 SSE）。
    emitServerEvent(event);
    const eventSessionId =
      event.session_id ?? (typeof data.session_id === 'string' ? data.session_id : null);
    const matchesCurrentView = eventSessionId === currentId;
    const matchesCurrentSession = currentId !== null && eventSessionId === currentId;
    switch (event.type) {
      case 'message_created': {
        if (!matchesCurrentView) break;
        scheduleMessageRefresh();
        schedulePreviewRefresh();
        break;
      }
      case 'labels_updated': {
        if (!matchesCurrentView) break;
        const rawMessage = data.message;
        const messageRecord =
          rawMessage && typeof rawMessage === 'object'
            ? (rawMessage as Record<string, unknown>)
            : null;
        const messageId =
          typeof data.message_id === 'string'
            ? data.message_id
            : messageRecord && typeof messageRecord.id === 'string'
              ? messageRecord.id
              : null;
        const rawLabels = Array.isArray(data.labels)
          ? data.labels
          : messageRecord && Array.isArray(messageRecord.labels)
            ? messageRecord.labels
            : null;
        if (messageId && rawLabels) {
          const nextLabels = normalizeLabels(rawLabels);
          setMessages((previous) =>
            previous.some((item) => item.id === messageId)
              ? previous.map((item) =>
                  item.id === messageId ? { ...item, labels: nextLabels } : item,
                )
              : previous,
          );
        }
        scheduleMessageRefresh();
        schedulePreviewRefresh();
        break;
      }
      case 'summary_started': {
        if (!matchesCurrentSession) break;
        setSummaryRetry(null);
        setSummaryProgress(null);
        setMinutesData((previous) =>
          previous ? { ...previous, summarizing: true, summary_job_status: 'running' } : previous,
        );
        setMinutesNonce((value) => value + 1);
        break;
      }
      case 'summary_progress': {
        if (!matchesCurrentSession) break;
        const total = asNumber(data.total);
        const done = asNumber(data.done);
        if (total > 0) {
          setSummaryProgress({
            stage: typeof data.stage === 'string' ? data.stage : 'segment',
            done: Math.max(0, Math.min(done, total)),
            total,
            level: typeof data.level === 'number' ? data.level : undefined,
          });
        }
        break;
      }
      case 'summary_ready': {
        if (!matchesCurrentSession) break;
        setSummaryRetry(null);
        setSummaryProgress(null);
        setMinutesData((previous) =>
          previous ? { ...previous, summarizing: false, summary_job_status: null } : previous,
        );
        setMinutesNonce((value) => value + 1);
        schedulePreviewRefresh();
        break;
      }
      case 'summary_failed': {
        if (!matchesCurrentSession) break;
        setSummaryRetry(null);
        setSummaryProgress(null);
        setMinutesData((previous) =>
          previous ? { ...previous, summarizing: false, summary_job_status: 'dead' } : previous,
        );
        setMinutesNonce((value) => value + 1);
        const attempts = asNumber(data.attempts);
        const maxAttempts = asNumber(data.max_attempts);
        const rawDetail = typeof data.message === 'string' ? data.message.trim() : '';
        const detail = rawDetail || '模型调用失败，请稍后重试';
        const attemptNote =
          attempts > 0 ? `（已尝试 ${attempts}${maxAttempts > 0 ? `/${maxAttempts}` : ''} 次）` : '';
        notify(`总结失败：${detail}${attemptNote}`, 'error');
        break;
      }
      case 'job_retry': {
        const jobType = typeof data.job_type === 'string' ? data.job_type : '';
        if (jobType && jobType !== 'rolling_summary') break;
        if (!matchesCurrentSession) break;
        setSummaryRetry({
          attempt: asNumber(data.attempt),
          maxAttempts: asNumber(data.max_attempts),
          delaySeconds: asNumber(data.delay_seconds),
          scheduledAt: typeof data.scheduled_at === 'number' ? data.scheduled_at : null,
          errorType: typeof data.error_type === 'string' ? data.error_type : '',
          message: typeof data.message === 'string' ? data.message : '',
        });
        break;
      }
      case 'image_ready':
      case 'image_failed': {
        if (!matchesCurrentView) break;
        scheduleMessageRefresh();
        schedulePreviewRefresh();
        break;
      }
      case 'session_created':
      case 'session_updated':
      case 'session_archived':
      case 'session_imported': {
        scheduleSessionsRefresh();
        break;
      }
      case 'reminder_due': {
        const reminderId = typeof data.reminder_id === 'string' ? data.reminder_id : '';
        const rawText = typeof data.text === 'string' ? data.text.trim() : '';
        const text = rawText || '提醒时间到了';
        const occurrence = data.occurrence_at ?? data.remind_at ?? '';
        const dedupeKey = `${reminderId}:${String(occurrence)}:${text}`;
        if (reminderSeenRef.current.has(dedupeKey)) break;
        if (reminderSeenRef.current.size > 500) reminderSeenRef.current = new Set();
        reminderSeenRef.current.add(dedupeKey);
        notify(`提醒：${text}`, 'info');
        showBrowserNotification(text, reminderId);
        break;
      }
      default:
        break;
    }
  };
  eventHandlerRef.current = handleServerEvent;

  // 应用级 SSE 订阅：Workspace 生命周期内只建立一条连接；切换会话不重连，事件在分发时按当前会话过滤。
  const sseEnabled = appConfig.capabilities?.sse !== false;
  useEffect(() => {
    if (!sseEnabled) {
      setEventState('closed');
      return;
    }
    const handle = api.subscribeEvents({
      onEvent: (event) => eventHandlerRef.current(event),
      onStateChange: (state) => setEventState(state),
    });
    return () => {
      handle.close();
      if (messageRefreshTimerRef.current !== null) {
        window.clearTimeout(messageRefreshTimerRef.current);
        messageRefreshTimerRef.current = null;
      }
      if (sessionsRefreshTimerRef.current !== null) {
        window.clearTimeout(sessionsRefreshTimerRef.current);
        sessionsRefreshTimerRef.current = null;
      }
      if (previewRefreshTimerRef.current !== null) {
        window.clearTimeout(previewRefreshTimerRef.current);
        previewRefreshTimerRef.current = null;
      }
    };
  }, [sseEnabled]);

  // 断线/重连状态轻提示：连接中 3 秒仍未成功或已断开时才显示，避免首屏闪烁。
  useEffect(() => {
    if (eventState === 'connected' || eventState === 'closed' || eventState === 'unauthorized') {
      setShowSseHint(false);
      return;
    }
    const delay = eventState === 'connecting' ? 3000 : 200;
    const timer = window.setTimeout(() => setShowSseHint(true), delay);
    return () => window.clearTimeout(timer);
  }, [eventState]);

  // 连接/重连成功后做一次温和补同步，弥补断线期间可能遗漏的事件。
  useEffect(() => {
    if (eventState !== 'connected') return;
    setMinutesNonce((value) => value + 1);
    scheduleSessionsRefresh();
    scheduleMessageRefresh();
  }, [eventState]);

  // 切换会话时清理仅在当前会话有意义的运行状态。
  useEffect(() => {
    setSummaryRetry(null);
    setSummaryProgress(null);
  }, [session?.id]);

  // 初始加载：拉取全部会话，并默认定位进行中的会话。
  useEffect(() => {
    let cancelled = false;
    setBooting(true);
    setBootError(null);
    void (async () => {
      try {
        const response = await api.listSessions();
        if (cancelled) return;
        const items = Array.isArray(response?.items) ? response.items : [];
        setSessions(items);
        setSession(items.find((item) => item.status === 'active') ?? null);
      } catch (bootFailure) {
        if (!cancelled) setBootError(errorMessage(bootFailure));
      } finally {
        if (!cancelled) setBooting(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [bootNonce]);

  // 时间线消息加载：会话视图按 seq，随手记录视图按时间。
  useEffect(() => {
    let cancelled = false;
    setTimelineLoading(true);
    setTimelineError(null);
    const sessionId = session?.id ?? null;
    void (async () => {
      try {
        const response = await api.listMessages(sessionId ?? undefined);
        if (cancelled) return;
        setMessages(sortMessages(normalizeMessageList(response), Boolean(sessionId)));
      } catch (timelineFailure) {
        if (!cancelled) {
          setMessages([]);
          setTimelineError(errorMessage(timelineFailure));
        }
      } finally {
        if (!cancelled) setTimelineLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [session?.id, session?.status, timelineNonce]);

  // 纪要总结加载：进行中或已归档会话都按会话读取。
  useEffect(() => {
    if (!session) {
      setMinutesData(null);
      setMinutesError(null);
      setMinutesLoading(false);
      return;
    }
    let cancelled = false;
    const sessionId = session.id;
    setMinutesLoading(true);
    setMinutesError(null);
    void (async () => {
      try {
        const response = await api.getMinutes(sessionId);
        if (cancelled) return;
        applyMinutesResponse(response, sessionId);
      } catch (minutesFailure) {
        if (!cancelled) setMinutesError(errorMessage(minutesFailure));
      } finally {
        if (!cancelled) setMinutesLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [session?.id, minutesNonce]);

  // SSE 已连接时只做 20 秒慢同步；未连接/重连期间回退 2 秒轮询，保证断线可用。
  useEffect(() => {
    if (!session || session.status !== 'active') return;
    const sessionId = session.id;
    let cancelled = false;
    const tick = async () => {
      if (cancelled) return;
      try {
        const response = await api.getMinutes(sessionId);
        if (!cancelled) applyMinutesResponse(response, sessionId);
      } catch {
        // 轮询失败时保留上一版，不打扰用户。
      }
    };
    const timer = window.setInterval(() => {
      void tick();
    }, eventState === 'connected' ? 20000 : 2000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [session?.id, session?.status, eventState]);

  // 切换会话时关闭 AI 排版弹窗，并让进行中的请求失效。
  useEffect(() => {
    aiRequestId.current += 1;
    setAiOpen(false);
    setAiLoading(false);
    setAiError(null);
    setAiHtml(null);
    setAiMeta(null);
    setAiFilename(null);
    setAiDownloading(false);
  }, [session?.id]);

  // 纪要预览数据（图文排布 + 配图 + 原始记录）：总结版本或记录数变化时刷新。
  useEffect(() => {
    if (!session) {
      setPreview(null);
      setPreviewLoading(false);
      return;
    }
    let cancelled = false;
    const sessionId = session.id;
    setPreviewLoading(true);
    void (async () => {
      try {
        const response = await api.getSessionPreview(sessionId);
        if (!cancelled) setPreview(response);
      } catch {
        if (!cancelled) setPreview(null);
      } finally {
        if (!cancelled) setPreviewLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [session?.id, session?.status, minutesData?.artifact?.id, minutesData?.head_seq, previewNonce]);

  // 进行中同步时间线（其它客户端或后端自动归属的消息）：SSE 连接后降为 20 秒慢同步，断开时回退 3 秒。
  useEffect(() => {
    if (!session || session.status !== 'active') return;
    const sessionId = session.id;
    let cancelled = false;
    const timer = window.setInterval(async () => {
      try {
        const response = await api.listMessages(sessionId);
        if (cancelled) return;
        const next = sortMessages(normalizeMessageList(response), true);
        setMessages((previous) => (sameMessageList(previous, next) ? previous : next));
      } catch {
        // ignore
      }
    }, eventState === 'connected' ? 20000 : 3000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [session?.id, session?.status, eventState]);

  // 无会话时轮询最近的随手记录：SSE 连接后降为 20 秒慢同步，断开时回退 5 秒。
  useEffect(() => {
    if (session) return;
    let cancelled = false;
    const timer = window.setInterval(async () => {
      try {
        const response = await api.listMessages();
        if (cancelled) return;
        const next = sortMessages(normalizeMessageList(response), false);
        setMessages((previous) => (sameMessageList(previous, next) ? previous : next));
      } catch {
        // ignore
      }
    }, eventState === 'connected' ? 20000 : 5000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [session, eventState]);

  const activeSession = sessions.find((item) => item.status === 'active') ?? null;

  const refreshSessions = async () => {
    setSessionsLoading(true);
    setSessionsError(null);
    try {
      await syncSessionsFromServer();
    } catch (sessionFailure) {
      setSessionsError(errorMessage(sessionFailure));
    } finally {
      setSessionsLoading(false);
    }
  };

  const openCreateModal = () => {
    setStartTitle('');
    setStartContext('');
    setStartContinueFrom('');
    setStartOpen(true);
    void refreshSessions();
  };

  const handleCreateSession = async () => {
    if (creating) return;
    const archiving = activeSession;
    setCreating(true);
    try {
      const title = startTitle.trim() || undefined;
      const context = startContext.trim() || undefined;
      const payload: CreateSessionPayload = { title, context };
      if (archiving) payload.archive_current = true;
      if (startContinueFrom) payload.continue_from = startContinueFrom;
      const response = await api.createSession(payload);
      if (!response?.session) throw new Error('后端未返回会话信息，请稍后重试');
      setSession(response.session);
      setSessions((previous) => upsertSession(previous, response.session));
      setStartOpen(false);
      setRecordsTab('minutes');
      changeView('records');
      let successText = archiving
        ? `已新建纪要「${response.session.title || '未命名纪要'}」，原纪要已归档，可随时在历史会话中查看和导出。`
        : '已开始记录，可以持续输入内容。';
      if (response.session.continued_from || response.session.continued_from_title) {
        const inheritedTitle = response.session.continued_from_title || '上一场';
        successText =
          '已新建纪要「' +
          (response.session.title || '未命名纪要') +
          '」，并继承《' +
          inheritedTitle +
          '》的要点。';
      }
      notify(successText, 'success');
      const warnings = Array.isArray(response.warnings)
        ? response.warnings.filter((item) => typeof item === 'string' && item.trim().length > 0)
        : [];
      if (warnings.length > 0) notify(warnings.slice(0, 2).join('；'), 'info');
      void (async () => {
        try {
          await syncSessionsFromServer();
        } catch {
          // 列表同步失败不影响新建结果。
        }
      })();
    } catch (startFailure) {
      notify(errorMessage(startFailure), 'error');
    } finally {
      setCreating(false);
    }
  };

  const handleSaveAutoSummary = async (seconds: number) => {
    if (!session || session.status !== 'active' || savingConfig) return;
    setSavingConfig(true);
    try {
      const response = await api.updateSession(session.id, { auto_summary_seconds: seconds });
      if (!response?.session) throw new Error('后端未返回会话信息，请稍后重试');
      setSession((previous) => (previous && previous.id === response.session.id ? response.session : previous));
      setSessions((previous) => upsertSession(previous, response.session));
      notify(
        seconds > 0 ? `已设置自动总结：每 ${seconds} 秒最多更新一次。` : '已关闭自动总结，仍可随时手动总结。',
        'success',
      );
    } catch (saveFailure) {
      notify(errorMessage(saveFailure), 'error');
    } finally {
      setSavingConfig(false);
    }
  };

  const handleRefreshSummary = async () => {
    if (!session || session.status !== 'active' || refreshing) return;
    if (minutesData?.summarizing) {
      notify('模型正在总结中，请等待完成后再试。', 'info');
      return;
    }
    if (session.head_seq < MIN_SUMMARY_RECORDS) {
      notify('至少 3 条记录后才能生成总结。', 'info');
      return;
    }
    setRefreshing(true);
    try {
      const response = await api.refreshSummary(session.id);
      const ignored = Boolean(response?.ignored);
      const refreshAll = Boolean(response?.refresh_all);
      // 立即进入“正在总结”状态，避免请求返回后到下一次轮询之间按钮短暂可点。
      setMinutesData((previous) =>
        previous ? { ...previous, summarizing: true, summary_job_status: 'queued' } : previous,
      );
      if (!minutesData) setMinutesNonce((value) => value + 1);
      const message =
        typeof response?.message === 'string' && response.message.trim().length > 0
          ? response.message
          : ignored
            ? '模型正在总结中，本次触发已忽略。'
            : refreshAll
              ? '已提交重新总结任务，完成后会生成新版本。'
              : '已提交总结任务，稍后会自动更新。';
      notify(message, ignored ? 'info' : 'success');
    } catch (refreshFailure) {
      notify(errorMessage(refreshFailure), 'error');
    } finally {
      setRefreshing(false);
    }
  };

  const handleExport = async () => {
    if (!session || exporting) return;
    if (!minutesData?.artifact) {
      notify('还没有可导出的总结。', 'info');
      return;
    }
    setExporting(true);
    try {
      const response = await api.exportSession(session.id);
      if (!response?.export) throw new Error('后端未返回导出文件信息，请稍后重试');
      const filename = await downloadExportFile(response.export);
      notify(`已开始下载 ${filename}`, 'success');
    } catch (exportFailure) {
      notify(errorMessage(exportFailure), 'error');
    } finally {
      setExporting(false);
    }
  };

  const closeAiModal = () => {
    aiRequestId.current += 1;
    setAiOpen(false);
    setAiLoading(false);
    setAiError(null);
    setAiHtml(null);
    setAiMeta(null);
    setAiFilename(null);
    setAiDownloading(false);
  };

  const loadAiPreview = async (force: boolean) => {
    if (!session || !minutesData?.artifact) {
      notify('还没有可排版的总结。', 'info');
      return;
    }
    const requestId = ++aiRequestId.current;
    setAiOpen(true);
    setAiLoading(true);
    setAiError(null);
    setAiHtml(null);
    setAiMeta(null);
    setAiFilename(null);
    try {
      const response = await api.composeAiPreview(session.id, force);
      if (requestId !== aiRequestId.current) return;
      setAiHtml(response.html);
      setAiMeta(response.document);
      setAiFilename(response.filename);
    } catch (aiFailure) {
      if (requestId !== aiRequestId.current) return;
      setAiError(errorMessage(aiFailure));
    } finally {
      if (requestId === aiRequestId.current) setAiLoading(false);
    }
  };

  const handleAiCompose = () => {
    if (!session || !minutesData?.artifact) {
      notify('还没有可排版的总结。', 'info');
      return;
    }
    void loadAiPreview(false);
  };

  const handleAiDownload = async () => {
    if (!session || aiDownloading) return;
    setAiDownloading(true);
    try {
      const response = await api.exportSession(session.id, 'ai');
      if (!response?.export) throw new Error('后端未返回导出文件信息，请稍后重试');
      const filename = await downloadExportFile(response.export);
      notify(`已开始下载 AI 排版 ${filename}`, 'success');
      closeAiModal();
    } catch (aiExportFailure) {
      notify(errorMessage(aiExportFailure), 'error');
    } finally {
      setAiDownloading(false);
    }
  };

  const handleAiDownloadStandard = () => {
    closeAiModal();
    void handleExport();
  };

  const handleMessageSent = (message: ChatMessage, returnedSession: Session | null) => {
    if (returnedSession) {
      setSessions((previous) => upsertSession(previous, returnedSession));
      setSession((current) => {
        if (current && current.id !== returnedSession.id) return current;
        return returnedSession;
      });
    }
    setMessages((previous) => withMessage(previous, message, Boolean(returnedSession ?? session)));
  };

  // 标签保存：统一调 API，成功后用返回的消息更新列表（失败由 Timeline 保持菜单打开，可重试）。
  const handleSaveMessageLabels = async (
    message: ChatMessage,
    labels: MessageLabel[],
  ): Promise<boolean> => {
    try {
      const response = await api.setMessageLabels(message.id, labels);
      const saved = response?.message;
      const nextMessage: ChatMessage =
        saved && typeof saved === 'object'
          ? {
              ...message,
              ...saved,
              labels: normalizeLabels(saved.labels ?? labels),
              attachments: Array.isArray(saved.attachments) ? saved.attachments : message.attachments,
            }
          : { ...message, labels };
      setMessages((previous) =>
        previous.some((item) => item.id === message.id)
          ? withMessage(previous, nextMessage, Boolean(sessionRef.current))
          : previous,
      );
      setPreviewNonce((value) => value + 1);
      return true;
    } catch (labelFailure) {
      notify(errorMessage(labelFailure), 'error');
      return false;
    }
  };

  // 待办行动项 → 任务/等待（用户点击确认；幂等；可撤销）。
  const handleImportActionItems = async () => {
    if (!session || importingActions) return;
    setImportingActions(true);
    try {
      const res = await api.importSessionActionItems(session.id);
      notify(`已把 ${res.imported} 条行动项加入任务/等待；可在「安排」查看，撤销可恢复。`, 'success');
      requestAppRefresh();
    } catch (importFailure) {
      notify(errorMessage(importFailure), 'error');
    } finally {
      setImportingActions(false);
    }
  };
  // 备份当前会话 JSONL（含附件）。
  const handleBackupJsonl = async () => {
    if (!session || backingUp) return;
    setBackingUp(true);
    try {
      const filename = await api.downloadSessionJsonl(session.id, true);
      notify(`已开始下载 ${filename}`, 'success');
    } catch (backupFailure) {
      notify(errorMessage(backupFailure), 'error');
    } finally {
      setBackingUp(false);
    }
  };

  // 历史项的小备份按钮：错误在 Workspace toast，抽屉只负责忙态。
  const handleBackupSession = async (target: Session) => {
    try {
      const filename = await api.downloadSessionJsonl(target.id, true);
      notify(`已开始下载 ${filename}`, 'success');
    } catch (backupFailure) {
      notify(errorMessage(backupFailure), 'error');
    }
  };

  // JSONL 导入成功后刷新会话列表（导入本身与 toast 在 HistoryDrawer 内完成）。
  const handleJsonlImported = async () => {
    try {
      await syncSessionsFromServer();
    } catch {
      // 列表同步失败不影响已完成的导入；后续 SSE/手动刷新会再同步。
    }
  };

  const handleOpenHistory = () => {
    setHistoryOpen(true);
    void refreshSessions();
  };

  const handleSelectSession = async (target: Session) => {
    setHistoryOpen(false);
    try {
      const response = await api.getSession(target.id);
      if (response?.session) {
        setSession(response.session);
        setSessions((previous) => upsertSession(previous, response.session));
        setRecordsTab('minutes');
        changeView('records');
        return;
      }
    } catch (selectFailure) {
      notify(errorMessage(selectFailure), 'error');
    }
    setSession(target);
    setRecordsTab('minutes');
    changeView('records');
  };

  const handleGoHome = () => {
    setHistoryOpen(false);
    setSession(activeSession);
    setRecordsTab('minutes');
    changeView('records');
  };

  const handleLlmSaved = (saved: LlmSettings) => {
    setAppConfig((previous) => ({
      ...previous,
      llm: {
        ...(previous.llm ?? {}),
        mock: saved.mock,
        configured: saved.has_api_key,
        model_fast: saved.model_fast,
        model_strong: saved.model_strong,
      },
      capabilities: {
        ...(previous.capabilities ?? {}),
        supports_images: saved.supports_images,
      },
    }));
    void (async () => {
      try {
        const loaded = await api.getConfig();
        setAppConfig(loaded);
      } catch {
        // 配置刷新失败时保留本地已保存的值。
      }
    })();
  };

  const handleRetryTimeline = () => setTimelineNonce((value) => value + 1);

  const handleReloadMinutes = () => {
    setMinutesNonce((value) => value + 1);
  };

  const maxUploadMbRaw = appConfig.limits?.max_upload_mb;
  const maxUploadMb =
    typeof maxUploadMbRaw === 'number' && maxUploadMbRaw > 0 ? maxUploadMbRaw : 50;
  const supportsImages = Boolean(appConfig.capabilities?.supports_images);

  const composerDisabledReason = !session
    ? null
    : session.status === 'active'
      ? null
      : session.status === 'archived'
        ? '已归档纪要只能查看和导出'
        : '纪要已丢弃，无法追加记录';
  const captureSessionId = session?.status === 'active' ? session.id : undefined;
  const bannerStatus = sessionStatusMeta(session?.status);
  const bannerMeta = session ? buildBannerMeta(session) : '';
  const inheritOptions = sessions.filter((item) => item.draft_version > 0);

  if (booting) {
    return (
      <div className="app-shell">
        <div className="boot-screen">
          <span className="brand-mark brand-mark-lg">
            <Icon name="sparkle" size={22} />
          </span>
          <h1 className="boot-title">WhimNote</h1>
          <div className="boot-loading">
            <Spinner size={18} />
            <span>正在加载…</span>
          </div>
        </div>
      </div>
    );
  }

  if (bootError) {
    return (
      <div className="app-shell">
        <div className="boot-screen">
          <span className="empty-icon">
            <Icon name="alert" size={22} />
          </span>
          <h1 className="boot-title">加载失败</h1>
          <p className="boot-desc">{bootError}</p>
          <div className="boot-actions">
            <button type="button" className="btn btn-primary" onClick={() => setBootNonce((value) => value + 1)}>
              <Icon name="refresh" size={14} />
              重试
            </button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="app-shell">
      <MobileBridge />
      <TopBar
        session={session}
        activeSession={activeSession}
        historyCount={sessions.length}
        onStart={openCreateModal}
        onCreate={openCreateModal}
        onOpenHistory={handleOpenHistory}
        onOpenSettings={() => setSettingsOpen(true)}
        view={view}
        onNavigate={changeView}
        onOpenAssistant={() => setAssistantOpen(true)}
        onQuickCapture={handleQuickCapture}
        inboxCount={inboxCount}
      />

      {view === 'today' ? (
        <TodayView
          notify={notify}
          eventState={eventState}
          onNavigate={changeView}
          onOpenInbox={() => openRecordsTab('inbox')}
          onInboxCount={setInboxCount}
          onAskAssistant={handleAskAssistant}
          focusCapture={focusCapture}
          onFocusCaptureConsumed={() => setFocusCapture(false)}
        />
      ) : null}

      {view === 'arrangement' ? (
        <ArrangementView
          notify={notify}
          eventState={eventState}
          tab={arrangementTab}
          onTabChange={setArrangementTab}
        />
      ) : null}

      {view === 'trip' ? (
        <div className="v06-trip-host">
          <TripView notify={(text, tone) => notify(text, tone === 'success' || tone === 'error' ? tone : 'info')} />
        </div>
      ) : null}

      {view === 'recall' ? <RecallView notify={notify} eventState={eventState} /> : null}

      {view === 'records' ? (
        <div className="v06-records-shell">
          <div className="v06-records-bar">
            <div className="v06-records-tabs" role="tablist" aria-label="记录分类">
              <button
                type="button"
                role="tab"
                aria-selected={recordsTab === 'inbox'}
                className={recordsTab === 'inbox' ? 'v06-records-tab is-active' : 'v06-records-tab'}
                onClick={() => setRecordsTab('inbox')}
              >
                <Icon name="inbox" size={14} />
                收件箱
                {inboxCount > 0 ? <span className="v06-tab-count">{inboxCount}</span> : null}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={recordsTab === 'minutes'}
                className={recordsTab === 'minutes' ? 'v06-records-tab is-active' : 'v06-records-tab'}
                onClick={() => setRecordsTab('minutes')}
              >
                <Icon name="note" size={14} />
                纪要工作台
              </button>
            </div>
            <span className="v06-records-hint">
              {recordsTab === 'minutes'
                ? '现有纪要工作台：持续记录 · 自动总结 · 标签 · 导出'
                : '原文与建议卡；接受后才写入，拒绝/忽略不会产生对象'}
            </span>
          </div>

          {recordsTab === 'minutes' ? (
            <div className="workspace">
        <section className="panel timeline-panel">
          {session && (
            <div className="session-banner">
              <div className="session-banner-main">
                <span className="session-banner-title">{session.title || '未命名纪要'}</span>
                <StatusBadge label={bannerStatus.label} tone={bannerStatus.tone} />
                {session.continued_from_title && (
                  <span
                    className="session-inherit-chip"
                    title={session.continued_from ? `继承自会话 ${session.continued_from}` : '继承自上一场纪要'}
                  >
                    <Icon name="history" size={11} />
                    继承自《{session.continued_from_title}》
                  </span>
                )}
                <span className="session-banner-meta">{bannerMeta}</span>
              </div>
              {session.status !== 'active' && (
                <button type="button" className="btn btn-ghost btn-sm" onClick={handleGoHome}>
                  <Icon name="back" size={14} />
                  返回随手记录
                </button>
              )}
            </div>
          )}
          {showSseHint && (
            <div className="sse-hint" role="status" aria-live="polite">
              <span className="sse-hint-dot" aria-hidden="true" />
              {eventState === 'reconnecting'
                ? '实时连接中断，正在自动重连… 已启用低频兜底同步'
                : '正在连接实时更新… 当前使用低频兜底同步'}
            </div>
          )}
          <Timeline
            session={session}
            messages={messages}
            loading={timelineLoading}
            error={timelineError}
            onRetry={handleRetryTimeline}
            onSaveLabels={handleSaveMessageLabels}
          />
          <Composer
            session={session}
            captureSessionId={captureSessionId}
            disabledReason={composerDisabledReason}
            maxUploadMb={maxUploadMb}
            supportsImages={supportsImages}
            urlImportEnabled={appConfig.capabilities?.url_import !== false}
            notify={notify}
            onSent={handleMessageSent}
          />
        </section>

        <SummaryPanel
          session={session}
          minutesData={minutesData}
          preview={preview}
          previewLoading={previewLoading}
          loading={minutesLoading}
          error={minutesError}
          config={appConfig}
          refreshing={refreshing}
          exporting={exporting}
          aiComposing={aiLoading}
          savingConfig={savingConfig}
          backingUp={backingUp}
          onImportActions={() => void handleImportActionItems()}
          importingActions={importingActions}
          summaryRetry={summaryRetry}
          summaryProgress={summaryProgress}
          onRefresh={() => void handleRefreshSummary()}
          onRetry={handleReloadMinutes}
          onExport={() => void handleExport()}
          onBackupJsonl={() => void handleBackupJsonl()}
          onAiCompose={handleAiCompose}
          onSaveAutoSummary={(seconds) => void handleSaveAutoSummary(seconds)}
        />
            </div>
          ) : (
            <div className="v06-view inbox-view">
              <div className="v06-page inbox-page">
                <InboxPanel notify={notify} eventState={eventState} onInboxCount={setInboxCount} />
              </div>
            </div>
          )}
        </div>
      ) : null}

      {aiOpen && (
        <AiPreviewModal
          loading={aiLoading}
          html={aiHtml}
          error={aiError}
          meta={aiMeta}
          filename={aiFilename}
          downloading={aiDownloading}
          onClose={closeAiModal}
          onRegenerate={() => void loadAiPreview(true)}
          onRetry={() => void loadAiPreview(true)}
          onDownload={() => void handleAiDownload()}
          onDownloadStandard={handleAiDownloadStandard}
        />
      )}

      {startOpen && (
        <NewSessionModal
          title={startTitle}
          context={startContext}
          continueFrom={startContinueFrom}
          inheritOptions={inheritOptions}
          archivingTitle={activeSession ? activeSession.title || '未命名纪要' : null}
          creating={creating}
          onTitleChange={setStartTitle}
          onContextChange={setStartContext}
          onContinueFromChange={setStartContinueFrom}
          onCancel={() => {
            if (!creating) setStartOpen(false);
          }}
          onConfirm={() => void handleCreateSession()}
        />
      )}

      <HistoryDrawer
        open={historyOpen}
        sessions={sessions}
        loading={sessionsLoading}
        error={sessionsError}
        currentSessionId={session?.id ?? null}
        notify={notify}
        onClose={() => setHistoryOpen(false)}
        onRefresh={() => void refreshSessions()}
        onSelect={(target) => void handleSelectSession(target)}
        onHome={handleGoHome}
        onImported={handleJsonlImported}
        onBackup={handleBackupSession}
      />

      <LlmSettingsModal
        open={settingsOpen}
        notify={notify}
        onClose={() => setSettingsOpen(false)}
        onSaved={handleLlmSaved}
        config={appConfig}
      />

      <AssistantDrawer
        open={assistantOpen}
        onOpen={() => setAssistantOpen(true)}
        onClose={() => setAssistantOpen(false)}
        notify={notify}
        eventState={eventState}
        initialInput={assistantSeed}
        onInitialInputConsumed={() => setAssistantSeed('')}
      />
    </div>
  );
}

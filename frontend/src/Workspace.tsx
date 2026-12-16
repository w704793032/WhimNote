import { useEffect, useRef, useState } from 'react';
import { api, downloadExportFile, errorMessage } from './api';
import type {
  AiDocumentMeta,
  AppConfig,
  ChatMessage,
  DocumentPreview,
  LlmSettings,
  MinutesResponse,
  NotifyFn,
  Session,
} from './types';
import { formatDateTime, sessionStatusMeta } from './lib/format';
import { normalizeMessageList, sameMessageList, sortMessages, withMessage } from './lib/messages';
import { TopBar } from './components/TopBar';
import { Timeline } from './components/Timeline';
import { Composer } from './components/Composer';
import { SummaryPanel } from './components/SummaryPanel';
import { HistoryDrawer } from './components/HistoryDrawer';
import { LlmSettingsModal } from './components/LlmSettingsModal';
import { AiPreviewModal } from './components/AiPreviewModal';
import { Icon } from './components/Icon';
import { Modal, Spinner, StatusBadge } from './components/common';

interface WorkspaceProps {
  config: AppConfig;
  notify: NotifyFn;
  onLogout: () => void;
}

const MIN_SUMMARY_RECORDS = 3;

function normalizeMinutes(response: MinutesResponse | null | undefined): MinutesResponse {
  const versions = response && Array.isArray(response.versions) ? response.versions : [];
  return {
    session_status: response?.session_status ?? 'active',
    head_seq: typeof response?.head_seq === 'number' ? response.head_seq : 0,
    auto_summary_seconds:
      typeof response?.auto_summary_seconds === 'number' ? response.auto_summary_seconds : 0,
    summarizing: Boolean(response?.summarizing),
    summary_job_status: response?.summary_job_status ?? null,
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
    (a.artifact?.covered_to_seq ?? null) === (b.artifact?.covered_to_seq ?? null)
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
  archivingTitle: string | null;
  creating: boolean;
  onTitleChange: (value: string) => void;
  onContextChange: (value: string) => void;
  onCancel: () => void;
  onConfirm: () => void;
}

function NewSessionModal({
  title,
  context,
  archivingTitle,
  creating,
  onTitleChange,
  onContextChange,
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

export function Workspace({ config, notify, onLogout }: WorkspaceProps) {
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

  const [startOpen, setStartOpen] = useState(false);
  const [startTitle, setStartTitle] = useState('');
  const [startContext, setStartContext] = useState('');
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

  useEffect(() => {
    setAppConfig(config);
  }, [config]);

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

  // 进行中每 2 秒刷新一次 /minutes；版本没变化时不更新 state。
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
    }, 2000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [session?.id, session?.status]);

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
  }, [session?.id, session?.status, minutesData?.artifact?.id, minutesData?.head_seq]);

  // 进行中同步时间线（其它客户端或后端自动归属的消息）。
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
    }, 3000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [session?.id, session?.status]);

  // 无会话时轮询最近的随手记录。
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
    }, 5000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [session]);

  const activeSession = sessions.find((item) => item.status === 'active') ?? null;

  const refreshSessions = async () => {
    setSessionsLoading(true);
    setSessionsError(null);
    try {
      const response = await api.listSessions();
      const items = Array.isArray(response?.items) ? response.items : [];
      setSessions(items);
      setSession((previous) => {
        if (!previous) return previous;
        const fresh = items.find((item) => item.id === previous.id);
        return fresh ?? previous;
      });
    } catch (sessionFailure) {
      setSessionsError(errorMessage(sessionFailure));
    } finally {
      setSessionsLoading(false);
    }
  };

  const openCreateModal = () => {
    setStartTitle('');
    setStartContext('');
    setStartOpen(true);
  };

  const handleCreateSession = async () => {
    if (creating) return;
    const archiving = activeSession;
    setCreating(true);
    try {
      const title = startTitle.trim() || undefined;
      const context = startContext.trim() || undefined;
      const response = archiving
        ? await api.createSession({ title, context, archive_current: true })
        : await api.createSession({ title, context });
      if (!response?.session) throw new Error('后端未返回会话信息，请稍后重试');
      setSession(response.session);
      setSessions((previous) => upsertSession(previous, response.session));
      setStartOpen(false);
      notify(
        archiving
          ? `已新建纪要「${response.session.title || '未命名纪要'}」，原纪要已归档，可随时在历史会话中查看和导出。`
          : '已开始记录，可以持续输入内容。',
        'success',
      );
      void (async () => {
        try {
          const listResponse = await api.listSessions();
          const items = Array.isArray(listResponse?.items) ? listResponse.items : [];
          setSessions(items);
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
        return;
      }
    } catch (selectFailure) {
      notify(errorMessage(selectFailure), 'error');
    }
    setSession(target);
  };

  const handleGoHome = () => {
    setHistoryOpen(false);
    setSession(activeSession);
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
            <button type="button" className="btn btn-ghost" onClick={onLogout}>
              <Icon name="logout" size={14} />
              退出登录
            </button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="app-shell">
      <TopBar
        session={session}
        activeSession={activeSession}
        historyCount={sessions.length}
        onStart={openCreateModal}
        onCreate={openCreateModal}
        onOpenHistory={handleOpenHistory}
        onOpenSettings={() => setSettingsOpen(true)}
        onLogout={onLogout}
      />

      <div className="workspace">
        <section className="panel timeline-panel">
          {session && (
            <div className="session-banner">
              <div className="session-banner-main">
                <span className="session-banner-title">{session.title || '未命名纪要'}</span>
                <StatusBadge label={bannerStatus.label} tone={bannerStatus.tone} />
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
          <Timeline
            session={session}
            messages={messages}
            loading={timelineLoading}
            error={timelineError}
            onRetry={handleRetryTimeline}
          />
          <Composer
            session={session}
            captureSessionId={captureSessionId}
            disabledReason={composerDisabledReason}
            maxUploadMb={maxUploadMb}
            supportsImages={supportsImages}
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
          onRefresh={() => void handleRefreshSummary()}
          onRetry={handleReloadMinutes}
          onExport={() => void handleExport()}
          onAiCompose={handleAiCompose}
          onSaveAutoSummary={(seconds) => void handleSaveAutoSummary(seconds)}
        />
      </div>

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
          archivingTitle={activeSession ? activeSession.title || '未命名纪要' : null}
          creating={creating}
          onTitleChange={setStartTitle}
          onContextChange={setStartContext}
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
        onClose={() => setHistoryOpen(false)}
        onRefresh={() => void refreshSessions()}
        onSelect={(target) => void handleSelectSession(target)}
        onHome={handleGoHome}
      />

      <LlmSettingsModal
        open={settingsOpen}
        notify={notify}
        onClose={() => setSettingsOpen(false)}
        onSaved={handleLlmSaved}
      />
    </div>
  );
}

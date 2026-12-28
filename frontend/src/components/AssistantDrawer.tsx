// 全局助理抽屉：右下角按钮 / Ctrl+K 打开；线程历史、新对话、消息、进度、change_set 卡片。
import { useEffect, useRef, useState } from 'react';
import { api, errorMessage } from '../api';
import type {
  AgentMessage,
  AgentThread,
  Change,
  EventStreamState,
  NotifyFn,
} from '../types';
import { requestAppRefresh, useServerEvent } from './appBus';
import { ChangeCard } from './ChangeCard';
import { SimpleMarkdown } from './SimpleMarkdown';
import { Icon } from './Icon';
import { Spinner } from './common';
import { V06Empty, V06Error, V06Loading, V06Notice } from './v06';
import { friendlyDateTime } from '../views/date';

const QUICK_PROMPTS = [
  '今天有什么安排？',
  '帮我记一下：明天下午三点提醒我交报告',
  '上次答应老王什么？',
  '把今天到期的任务列出来',
];

function normalizeMessages(raw: AgentMessage[] | null | undefined): AgentMessage[] {
  const list = Array.isArray(raw) ? raw : [];
  return list
    .filter((item): item is AgentMessage => Boolean(item && typeof item === 'object' && typeof item.id === 'string'))
    .sort((a, b) => (a.created_at ?? 0) - (b.created_at ?? 0));
}

function upsertThread(list: AgentThread[], thread: AgentThread): AgentThread[] {
  const index = list.findIndex((item) => item.id === thread.id);
  if (index < 0) return [thread, ...list];
  const next = [...list];
  next[index] = { ...next[index], ...thread };
  return next;
}

function citationLabel(citation: Record<string, unknown>, index: number): string {
  for (const key of ['title', 'source_title', 'doc_id', 'id']) {
    const value = citation[key];
    if (typeof value === 'string' && value.trim()) return value.trim();
  }
  return `来源 ${index + 1}`;
}

interface AssistantDrawerProps {
  open: boolean;
  onOpen: () => void;
  onClose: () => void;
  notify: NotifyFn;
  eventState: EventStreamState;
  /** 从今日主命令框带入的文本：打开时新建对话并预填输入框（不自动发送）。 */
  initialInput?: string;
  onInitialInputConsumed?: () => void;
}

export function AssistantDrawer({ open, onOpen, onClose, notify, eventState, initialInput, onInitialInputConsumed }: AssistantDrawerProps) {
  const [threads, setThreads] = useState<AgentThread[]>([]);
  const [threadsLoading, setThreadsLoading] = useState(false);
  const [threadsError, setThreadsError] = useState<string | null>(null);
  const [view, setView] = useState<'chat' | 'history'>('chat');
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null);
  const [messages, setMessages] = useState<AgentMessage[]>([]);
  const [messagesLoading, setMessagesLoading] = useState(false);
  const [messagesError, setMessagesError] = useState<string | null>(null);
  const [changes, setChanges] = useState<Record<string, Change>>({});
  const [input, setInput] = useState('');
  const [pendingUser, setPendingUser] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [progress, setProgress] = useState<string[]>([]);
  const [turnError, setTurnError] = useState<string | null>(null);

  const activeThreadIdRef = useRef<string | null>(null);
  const messagesRef = useRef<AgentMessage[]>([]);
  const changesRef = useRef<Record<string, Change>>({});
  const threadLoadSeq = useRef(0);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);

  const mergeChanges = (incoming: Change[]) => {
    if (!Array.isArray(incoming) || incoming.length === 0) return;
    const next = { ...changesRef.current };
    let changed = false;
    for (const change of incoming) {
      if (change && typeof change === 'object' && typeof change.id === 'string') {
        next[change.id] = change;
        changed = true;
      }
    }
    if (!changed) return;
    changesRef.current = next;
    setChanges(next);
  };

  const ensureChanges = async (ids: string[]) => {
    const missing = Array.from(new Set(ids.filter((id) => typeof id === 'string' && id && !changesRef.current[id])));
    if (missing.length === 0) return;
    await Promise.all(
      missing.map(async (id) => {
        try {
          const response = await api.getChange(id);
          if (response?.change?.id) mergeChanges([response.change]);
        } catch {
          // 单条变更不可用：卡片位置会显示「部分变更详情暂不可用」，不影响对话。
        }
      }),
    );
  };

  const refreshChanges = async () => {
    try {
      const response = await api.listChanges({ limit: 200 });
      const list = Array.isArray(response?.changes) ? response.changes : [];
      mergeChanges(list);
    } catch {
      // 列表失败时仍可通过 ensureChanges 单条加载。
    }
  };

  const loadThreads = async (silent = false) => {
    if (!silent) setThreadsLoading(true);
    try {
      const response = await api.listAgentThreads('assistant');
      const list = Array.isArray(response?.threads) ? response.threads : [];
      setThreads(
        list.filter((item) => Boolean(item && typeof item === 'object' && typeof item.id === 'string')),
      );
      setThreadsError(null);
    } catch (failure) {
      setThreadsError(errorMessage(failure));
    } finally {
      if (!silent) setThreadsLoading(false);
    }
  };

  const loadCurrentThread = async (silent: boolean) => {
    const id = activeThreadIdRef.current;
    if (!id) return;
    const seq = threadLoadSeq.current;
    if (!silent) setMessagesLoading(true);
    try {
      const response = await api.getAgentThread(id);
      if (seq !== threadLoadSeq.current || activeThreadIdRef.current !== id) return;
      const list = normalizeMessages(response?.messages);
      messagesRef.current = list;
      setMessages(list);
      setMessagesError(null);
      if (response?.thread && typeof response.thread === 'object') {
        setThreads((previous) => upsertThread(previous, response.thread as AgentThread));
      }
      const ids = list.flatMap((message) => (Array.isArray(message.change_set_ids) ? message.change_set_ids : []));
      if (ids.length > 0) void ensureChanges(ids);
    } catch (failure) {
      if (!silent && seq === threadLoadSeq.current) setMessagesError(errorMessage(failure));
    } finally {
      if (!silent && seq === threadLoadSeq.current) setMessagesLoading(false);
    }
  };

  const openThread = async (id: string) => {
    threadLoadSeq.current += 1;
    activeThreadIdRef.current = id;
    setActiveThreadId(id);
    setView('chat');
    messagesRef.current = [];
    setMessages([]);
    setMessagesError(null);
    setMessagesLoading(true);
    setTurnError(null);
    setProgress([]);
    setPendingUser(null);
    await loadCurrentThread(false);
  };

  const startNew = () => {
    threadLoadSeq.current += 1;
    activeThreadIdRef.current = null;
    setActiveThreadId(null);
    messagesRef.current = [];
    setMessages([]);
    setMessagesError(null);
    setMessagesLoading(false);
    setTurnError(null);
    setProgress([]);
    setPendingUser(null);
    setInput('');
    setView('chat');
    window.setTimeout(() => inputRef.current?.focus(), 30);
  };

  // 从今日带入文本：新开一条对话，把文本放进输入框并聚焦；用户确认后再发送。
  useEffect(() => {
    if (!open || !initialInput) return;
    startNew();
    setInput(initialInput);
    onInitialInputConsumed?.();
    window.setTimeout(() => inputRef.current?.focus(), 80);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, initialInput]);
  // 打开抽屉：刷新线程列表、变更详情，并静默同步当前线程。
  useEffect(() => {
    if (!open) return;
    void loadThreads();
    void refreshChanges();
    if (activeThreadIdRef.current) void loadCurrentThread(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useServerEvent((event) => {
    if (!open) return;
    const data = event.data ?? {};
    if (event.type === 'agent_progress') {
      const threadId = typeof data.thread_id === 'string' ? data.thread_id : '';
      const mine = !activeThreadIdRef.current || !threadId || threadId === activeThreadIdRef.current;
      if (sending && mine) {
        const label = typeof data.label === 'string' && data.label.trim() ? data.label.trim() : '正在处理…';
        setProgress((previous) => (previous[previous.length - 1] === label ? previous : [...previous.slice(-5), label]));
      }
      return;
    }
    if (event.type === 'agent_message_created') {
      const threadId = typeof data.thread_id === 'string' ? data.thread_id : '';
      if (activeThreadIdRef.current && threadId === activeThreadIdRef.current && !sending) {
        void loadCurrentThread(true);
      }
      return;
    }
    if (event.type === 'change_set_created' || event.type === 'change_set_resolved') {
      void refreshChanges();
    }
  });

  // Esc 关闭抽屉（若设置弹窗在最上层，让弹窗自己处理）。
  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      if (document.querySelector('.modal-backdrop')) return;
      onClose();
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [open, onClose]);

  // 打开或切换对话后聚焦输入框。
  useEffect(() => {
    if (!open || view !== 'chat') return;
    const timer = window.setTimeout(() => inputRef.current?.focus(), 60);
    return () => window.clearTimeout(timer);
  }, [open, view, activeThreadId]);

  // 新消息 / 进度出现时滚动到底部。
  useEffect(() => {
    if (!open || view !== 'chat') return;
    const container = scrollRef.current;
    if (container) container.scrollTop = container.scrollHeight;
  }, [open, view, messages, pendingUser, sending, progress]);

  const handleChangeChanged = (updated: Change | null) => {
    if (updated) mergeChanges([updated]);
    else void refreshChanges();
    requestAppRefresh();
  };

  const handleSend = async () => {
    const text = input.trim();
    if (!text || sending) return;
    const startedThreadId = activeThreadIdRef.current;
    setInput('');
    setSending(true);
    setTurnError(null);
    setProgress(['正在思考…']);
    setPendingUser(text);
    try {
      const response = await api.postAgentTurn({
        text,
        thread_id: startedThreadId ?? undefined,
        scope: 'general',
      });
      const returnedThreadId =
        typeof response?.thread_id === 'string' && response.thread_id
          ? response.thread_id
          : startedThreadId;
      if (returnedThreadId && returnedThreadId !== activeThreadIdRef.current) {
        threadLoadSeq.current += 1;
        activeThreadIdRef.current = returnedThreadId;
        setActiveThreadId(returnedThreadId);
      }
      if (response?.thread && typeof response.thread === 'object' && typeof response.thread.id === 'string') {
        setThreads((previous) => upsertThread(previous, response.thread as AgentThread));
      }
      const userMessage = response?.user_message && typeof response.user_message === 'object' ? response.user_message : null;
      const assistantMessage =
        response?.assistant_message && typeof response.assistant_message === 'object' ? response.assistant_message : null;
      let nextMessages: AgentMessage[] = [];
      if (returnedThreadId && (userMessage || assistantMessage)) {
        nextMessages = [...messagesRef.current];
        if (userMessage && !nextMessages.some((item) => item.id === userMessage.id)) nextMessages.push(userMessage);
        if (assistantMessage && !nextMessages.some((item) => item.id === assistantMessage.id)) nextMessages.push(assistantMessage);
        nextMessages.sort((a, b) => (a.created_at ?? 0) - (b.created_at ?? 0));
      } else if (returnedThreadId) {
        try {
          const detail = await api.getAgentThread(returnedThreadId);
          nextMessages = normalizeMessages(detail?.messages);
          if (detail?.thread && typeof detail.thread.id === 'string') {
            setThreads((previous) => upsertThread(previous, detail.thread as AgentThread));
          }
        } catch {
          // 下面用返回内容兜底构造消息。
        }
        if (nextMessages.length === 0) {
          nextMessages = [...messagesRef.current];
          const nowSeconds = Math.floor(Date.now() / 1000);
          nextMessages.push({
            id: `local-user-${Date.now()}`,
            thread_id: returnedThreadId,
            role: 'user',
            content_md: text,
            created_at: nowSeconds,
          });
          const replyText = typeof response?.reply === 'string' ? response.reply.trim() : '';
          if (replyText) {
            nextMessages.push({
              id: `local-assistant-${Date.now()}`,
              thread_id: returnedThreadId,
              role: 'assistant',
              content_md: replyText,
              created_at: nowSeconds + 1,
              change_set_ids: [],
            });
          }
        }
      }
      if (nextMessages.length > 0) {
        messagesRef.current = nextMessages;
        setMessages(nextMessages);
      }

      const incomingChanges: Change[] = [];
      const changeIds: string[] = [];
      const rawChanges = Array.isArray(response?.change_sets) ? response.change_sets : [];
      for (const entry of rawChanges) {
        if (typeof entry === 'string') changeIds.push(entry);
        else if (entry && typeof entry === 'object' && typeof (entry as Change).id === 'string') {
          incomingChanges.push(entry as Change);
        }
      }
      for (const message of [userMessage, assistantMessage]) {
        if (!message || !Array.isArray(message.change_set_ids)) continue;
        for (const id of message.change_set_ids) if (typeof id === 'string') changeIds.push(id);
      }
      if (incomingChanges.length > 0) mergeChanges(incomingChanges);
      if (changeIds.length > 0) void ensureChanges(changeIds);
      if (returnedThreadId) {
        void loadThreads(true);
        void refreshChanges();
      }
      if (typeof response?.error === 'string' && response.error.trim()) setTurnError(response.error.trim());
      if (!returnedThreadId) setTurnError('助理没有返回线程信息，请稍后重试。');
      // 写入（任务/提醒/日程/记忆/收件箱）后让其它视图重新取数；SSE 在线时也会触发，重复刷新已做防抖。
      requestAppRefresh();
    } catch (failure) {
      const message = errorMessage(failure);
      setTurnError(message);
      setInput(text);
      notify(message, 'error');
    } finally {
      setPendingUser(null);
      setSending(false);
      setProgress([]);
    }
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      if (!sending) void handleSend();
    }
  };

  const activeThread = activeThreadId ? threads.find((item) => item.id === activeThreadId) ?? null : null;
  const hasMessages = messages.length > 0 || pendingUser !== null;
  const showQuickPrompts = !hasMessages && !sending && !messagesLoading && !messagesError;

  return (
    <>
      {!open ? (
        <button
          type="button"
          className="agent-fab"
          onClick={onOpen}
          aria-label="打开全局助理（Ctrl+K）"
          title="全局助理（Ctrl+K）"
        >
          <span className="agent-fab-icon">
            <Icon name="sparkle" size={17} />
          </span>
          <span className="agent-fab-label">助理</span>
          <kbd className="v06-kbd agent-fab-kbd">Ctrl K</kbd>
        </button>
      ) : null}

      {open ? (
        <div className="agent-layer">
          <div className="agent-backdrop" onClick={onClose} aria-hidden="true" />
          <aside className="agent-drawer" role="dialog" aria-modal="true" aria-label="全局助理">
            <header className="agent-head">
              <div className="agent-head-title">
                <span className="agent-head-icon">
                  <Icon name="sparkle" size={16} />
                </span>
                <div className="agent-head-text">
                  <strong>助理</strong>
                  <span className="agent-head-sub">
                    {view === 'history' ? '历史对话' : activeThread?.title || '新对话'} · 记录 / 事务 / 回忆
                  </span>
                </div>
              </div>
              <div className="agent-head-actions">
                <button type="button" className="btn btn-ghost btn-sm" onClick={startNew} title="新对话">
                  <Icon name="plus" size={13} />
                  新对话
                </button>
                <button
                  type="button"
                  className={view === 'history' ? 'btn btn-soft btn-sm' : 'btn btn-ghost btn-sm'}
                  onClick={() => setView(view === 'history' ? 'chat' : 'history')}
                  title="查看历史对话"
                  aria-pressed={view === 'history'}
                >
                  <Icon name="history" size={13} />
                  历史
                  {threads.length > 0 ? <span className="count-pill">{threads.length}</span> : null}
                </button>
                <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭助理" title="关闭（Esc）">
                  <Icon name="close" size={16} />
                </button>
              </div>
            </header>

            {view === 'history' ? (
              <div className="agent-history">
                <div className="agent-history-head">
                  <div>
                    <h2 className="agent-history-title">历史对话</h2>
                    <p className="v06-hint">选择一条继续聊，或点「新对话」开始新的。</p>
                  </div>
                  <button type="button" className="btn btn-primary btn-sm" onClick={startNew}>
                    <Icon name="plus" size={13} />
                    新对话
                  </button>
                </div>
                {threadsError ? (
                  <V06Notice tone="error">
                    <span>
                      历史对话加载失败：{threadsError}{' '}
                      <button type="button" className="v06-linkbtn" onClick={() => void loadThreads()}>
                        重试
                      </button>
                    </span>
                  </V06Notice>
                ) : null}
                {threadsLoading && threads.length === 0 ? (
                  <V06Loading label="正在加载历史对话…" />
                ) : threads.length === 0 ? (
                  <V06Empty
                    compact
                    icon="history"
                    title="还没有历史对话"
                    description="在输入框问点什么，对话会自动保留在这里。"
                  />
                ) : (
                  <ul className="agent-thread-list">
                    {threads.map((thread) => {
                      const preview =
                        (typeof thread.last_message_preview === 'string' && thread.last_message_preview.trim()) ||
                        (typeof thread.last_message === 'string' && thread.last_message.trim()) ||
                        '';
                      const count = typeof thread.message_count === 'number' ? thread.message_count : null;
                      const timestamp = thread.last_message_at ?? thread.updated_at ?? thread.created_at;
                      const active = thread.id === activeThreadId;
                      return (
                        <li key={thread.id}>
                          <button
                            type="button"
                            className={active ? 'agent-thread is-active' : 'agent-thread'}
                            onClick={() => void openThread(thread.id)}
                          >
                            <div className="agent-thread-top">
                              <span className="agent-thread-title">{thread.title || '新对话'}</span>
                              <span className="agent-thread-time">{friendlyDateTime(timestamp)}</span>
                            </div>
                            {preview ? <span className="agent-thread-preview">{preview}</span> : null}
                            <span className="agent-thread-meta">
                              {count !== null ? `${count} 条消息` : '对话'}
                              {active ? ' · 当前对话' : ''}
                            </span>
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </div>
            ) : (
              <>
                <div className="agent-messages" ref={scrollRef} aria-live="polite">
                  {messagesLoading ? (
                    <V06Loading label="正在加载对话…" />
                  ) : messagesError ? (
                    <V06Error
                      message={messagesError}
                      onRetry={() => void loadCurrentThread(false)}
                      title="对话加载失败"
                    />
                  ) : !hasMessages ? (
                    <div className="agent-empty">
                      <span className="agent-empty-icon">
                        <Icon name="sparkle" size={22} />
                      </span>
                      <h2 className="agent-empty-title">有什么可以帮你？</h2>
                      <p className="agent-empty-desc">
                        可以问今天/接下来有什么、让我记下任务、提醒、日程或记忆，也可以帮你查过去的记录。写入会先给出变更卡片，可确认、拒绝或撤销。
                      </p>
                    </div>
                  ) : null}

                  {messages.map((message) => {
                    const isUser = message.role === 'user';
                    const content = message.content_md ?? message.content ?? '';
                    const changeIds = Array.isArray(message.change_set_ids) ? message.change_set_ids : [];
                    const messageChanges = changeIds
                      .map((id) => changes[id])
                      .filter((item): item is Change => Boolean(item));
                    const citations = Array.isArray(message.citations) ? message.citations : [];
                    return (
                      <div className={isUser ? 'agent-msg is-user' : 'agent-msg is-assistant'} key={message.id}>
                        <div className="agent-msg-avatar" aria-hidden="true">
                          {isUser ? '我' : <Icon name="sparkle" size={14} />}
                        </div>
                        <div className="agent-msg-body">
                          <div className="agent-msg-meta">
                            {isUser ? '我' : '助理'} · {friendlyDateTime(message.created_at)}
                          </div>
                          {isUser ? (
                            <div className="agent-user-text">{content}</div>
                          ) : (
                            <SimpleMarkdown text={content} className="agent-reply" />
                          )}
                          {citations.length > 0 ? (
                            <div className="agent-citations">
                              <span className="agent-citations-label">引用</span>
                              {citations.map((citation, index) => (
                                <span
                                  className="agent-citation"
                                  key={`${message.id}-cite-${index}`}
                                  title={typeof citation.quote === 'string' ? citation.quote : undefined}
                                >
                                  [{typeof citation.index === 'number' ? citation.index : index + 1}]{' '}
                                  {citationLabel(citation, index)}
                                </span>
                              ))}
                            </div>
                          ) : null}
                          {messageChanges.length > 0 ? (
                            <div className="chg-list agent-changes">
                              {messageChanges.map((change) => (
                                <ChangeCard
                                  key={change.id}
                                  change={change}
                                  notify={notify}
                                  compact
                                  onChanged={handleChangeChanged}
                                />
                              ))}
                            </div>
                          ) : null}
                          {changeIds.length > messageChanges.length ? (
                            <p className="v06-hint agent-change-missing">
                              有 {changeIds.length - messageChanges.length} 个变更集详情暂不可用（可能已过期或被清理）。
                            </p>
                          ) : null}
                        </div>
                      </div>
                    );
                  })}

                  {pendingUser !== null ? (
                    <div className="agent-msg is-user is-pending">
                      <div className="agent-msg-avatar" aria-hidden="true">我</div>
                      <div className="agent-msg-body">
                        <div className="agent-msg-meta">我 · 发送中</div>
                        <div className="agent-user-text">{pendingUser}</div>
                      </div>
                    </div>
                  ) : null}

                  {sending ? (
                    <div className="agent-progress" role="status" aria-live="polite">
                      <div className="agent-progress-head">
                        <Spinner size={13} />
                        <span>助理正在处理…</span>
                      </div>
                      <div className="agent-progress-steps">
                        {(progress.length > 0 ? progress : ['正在思考…']).map((label, index) => (
                          <span
                            key={`${label}-${index}`}
                            className={index === progress.length - 1 || progress.length === 0 ? 'agent-progress-step is-current' : 'agent-progress-step'}
                          >
                            {label}
                          </span>
                        ))}
                      </div>
                    </div>
                  ) : null}

                  {turnError ? (
                    <div className="agent-error">
                      <V06Notice tone="error" onClose={() => setTurnError(null)}>
                        <span>
                          {turnError}
                          {input.trim() ? '（输入已保留，可修改后重新发送）' : ''}
                        </span>
                      </V06Notice>
                    </div>
                  ) : null}
                </div>

                {showQuickPrompts ? (
                  <div className="agent-quick-prompts" aria-label="示例问题">
                    {QUICK_PROMPTS.map((prompt) => (
                      <button
                        type="button"
                        key={prompt}
                        className="agent-quick-prompt"
                        onClick={() => {
                          setInput(prompt);
                          inputRef.current?.focus();
                        }}
                      >
                        {prompt}
                      </button>
                    ))}
                  </div>
                ) : null}

                <form
                  className="agent-composer"
                  onSubmit={(event) => {
                    event.preventDefault();
                    void handleSend();
                  }}
                >
                  <textarea
                    ref={inputRef}
                    className="textarea agent-input"
                    rows={2}
                    value={input}
                    aria-label="对助理说"
                    placeholder="问点什么，或让助理帮你记…（Enter 发送，Shift+Enter 换行）"
                    onChange={(event) => setInput(event.target.value)}
                    onKeyDown={handleKeyDown}
                  />
                  <button
                    type="submit"
                    className="btn btn-primary agent-send"
                    disabled={sending || !input.trim()}
                    aria-label="发送给助理"
                  >
                    {sending ? <Spinner size={14} /> : <Icon name="send" size={14} />}
                    {sending ? '处理中…' : '发送'}
                  </button>
                </form>
                <div className="agent-foot">
                  <span className="v06-hint">
                    {eventState === 'connected' ? '实时进度已连接' : '实时连接未就绪，进度可能延迟'} · 写入会记为变更可撤销 · Ctrl+K 开关 · Esc 关闭
                  </span>
                </div>
              </>
            )}
          </aside>
        </div>
      ) : null}
    </>
  );
}
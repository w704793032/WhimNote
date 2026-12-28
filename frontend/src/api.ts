// 统一 API 访问层：v0.5.1 起访问口令已移除，本机 API 免鉴权直接访问；SSE 也用普通 fetch 订阅。
import type {
  AiPreviewResponse,
  AppConfig,
  AgentThreadDetailResponse,
  AgentThreadsResponse,
  AgentTurnPayload,
  AgentTurnResponse,
  Briefing,
  CalendarEvent,
  CalendarEventInput,
  CalendarEventPatch,
  CalendarMutationResponse,
  Change,
  ImageUsageMode,
  ChatMessage,
  CreateSessionPayload,
  CreateSessionResponse,
  Diagnostics,
  DocumentPreview,
  ExportFile,
  HealthInfo,
  InboxItem,
  InboxMessage,
  JsonlImportOptions,
  JsonlImportResult,
  LlmSettings,
  LlmSettingsUpdate,
  LlmTestResult,
  MemoryInput,
  MemoryItem,
  MemoryPatch,
  MessageListResponse,
  MessageSendResult,
  MinutesResponse,
  NewMessagePayload,
  RecallPayload,
  RecallResult,
  RefreshSummaryResult,
  Reminder,
  ReminderInput,
  ReminderPatch,
  SearchResponse,
  SearchStats,
  Session,
  SessionListResponse,
  Task,
  TaskInput,
  TaskMutationResponse,
  TaskPatch,
  TodayData,
  UpdateSessionPayload,
  UploadAttachment,
  UrlImportPayload,
  UrlImportResult,
} from './types';
import {
  subscribeEvents as subscribeEventsRaw,
  type EventStreamHandle,
  type EventStreamOptions,
} from './lib/events';

// 运行时推导子路径：本机根路径 '/' → '/api'；公网子路径 '/whimnote/' → '/whimnote/api'。
function computeAppBase(): string {
  if (typeof window === 'undefined') return '';
  const path = window.location.pathname || '/';
  if (path.endsWith('/')) return path.replace(/\/+$/, '');
  const slash = path.lastIndexOf('/');
  const last = slash >= 0 ? path.slice(slash + 1) : path;
  if (last.includes('.')) return slash > 0 ? path.slice(0, slash) : '';
  return path.replace(/\/+$/, '');
}
export const APP_BASE = computeAppBase();
export const API_BASE = `${APP_BASE}/api`;
export class ApiError extends Error {
  readonly status: number;
  readonly code?: string;

  constructor(message: string, status = 0, code?: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    if (code) this.code = code;
  }
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error && error.message) return error.message;
  return '发生未知错误，请稍后重试';
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  json?: unknown;
  form?: FormData;
  /** 直接发送文本请求体（JSONL 导入等）。 */
  textBody?: string;
  contentType?: string;
  blob?: boolean;
}

interface ParsedError {
  message: string;
  code?: string;
}

const STATUS_FALLBACK: Record<number, string> = {
  400: '请求无效，请检查输入后重试。',
  401: '请求未授权（服务可能仍在要求访问口令，请升级后端）。',
  403: '没有访问权限。',
  404: '请求的资源不存在。',
  409: '操作冲突，请刷新后重试。',
  413: '文件过大，超出上传限制。',
  422: '请求参数不合法，请检查输入。',
  429: '请求过于频繁，请稍后再试。',
  500: '服务内部错误，请稍后重试。',
  502: '服务暂时不可用，请稍后重试。',
  503: '服务暂时不可用，请稍后重试。',
};

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method, json, form } = options;

  const headers: Record<string, string> = { Accept: 'application/json' };

  let body: BodyInit | undefined;
  if (form) {
    body = form;
  } else if (json !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(json);
  } else if (options.textBody !== undefined) {
    headers['Content-Type'] = options.contentType ?? 'text/plain; charset=utf-8';
    body = options.textBody;
  }

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      method: method ?? (body ? 'POST' : 'GET'),
      headers,
      body,
    });
  } catch {
    throw new ApiError('无法连接后端服务（127.0.0.1:8000），请确认本机服务已启动。');
  }

  if (!response.ok) {
    const parsed = await readError(response);
    throw new ApiError(parsed.message, response.status, parsed.code);
  }

  if (options.blob) {
    return (await response.blob()) as unknown as T;
  }

  const text = await response.text();
  if (!text) return undefined as T;
  try {
    return JSON.parse(text) as T;
  } catch {
    return text as unknown as T;
  }
}

function extractError(data: unknown): ParsedError | null {
  if (!data || typeof data !== 'object') return null;
  const record = data as Record<string, unknown>;
  const error = record.error;
  if (typeof error === 'string') return { message: error };
  if (error && typeof error === 'object') {
    const nested = error as Record<string, unknown>;
    const message =
      typeof nested.message === 'string'
        ? nested.message
        : typeof nested.detail === 'string'
          ? nested.detail
          : null;
    const code = typeof nested.code === 'string' ? nested.code : undefined;
    if (message) return { message, code };
  }
  if (typeof record.detail === 'string') return { message: record.detail };
  if (Array.isArray(record.detail)) return { message: '请求参数不合法，请检查输入。' };
  if (typeof record.message === 'string') return { message: record.message };
  return null;
}

async function readError(response: Response): Promise<ParsedError> {
  const fallback = STATUS_FALLBACK[response.status] ?? `请求失败（HTTP ${response.status}）。`;
  try {
    const text = (await response.text()).trim();
    if (!text || text.startsWith('<')) return { message: fallback };
    try {
      const data: unknown = JSON.parse(text);
      const parsed = extractError(data);
      return parsed ?? { message: fallback };
    } catch {
      return { message: text.length > 160 ? `${text.slice(0, 160)}…` : text };
    }
  } catch {
    return { message: fallback };
  }
}

function resolveApiUrl(path: string): string {
  if (/^https?:\/\//i.test(path)) return path;
  if (path.startsWith('/api')) return `${APP_BASE}${path}`;
  return path.startsWith('/') ? `${API_BASE}${path}` : `${API_BASE}/${path}`;
}

function parseFilenameFromDisposition(header: string | null): string | null {
  if (!header) return null;
  try {
    const utf8 = /filename\*=UTF-8''([^;]+)/i.exec(header);
    if (utf8?.[1]) return decodeURIComponent(utf8[1].trim());
    const quoted = /filename="([^"]+)"/i.exec(header);
    if (quoted?.[1]) return quoted[1];
    const bare = /filename=([^;]+)/i.exec(header);
    if (bare?.[1]) return bare[1].trim();
    return null;
  } catch {
    return null;
  }
}

function triggerDownload(blob: Blob, filename: string): void {
  // Android 混合 App：WebView 对 blob URL 的下载支持不稳定，改由原生写入「下载/WhimNote」。
  const native = typeof window !== 'undefined' ? window.WhimNative : undefined;
  if (native && typeof native.saveBase64File === 'function') {
    try {
      const reader = new FileReader();
      reader.onload = () => {
        try {
          const data = typeof reader.result === 'string' ? reader.result : '';
          const comma = data.indexOf(',');
          native.saveBase64File!(filename, blob.type || 'application/octet-stream', comma >= 0 ? data.slice(comma + 1) : data);
        } catch {
          // 忽略：原生保存失败时页面已有 Toast 提示。
        }
      };
      reader.readAsDataURL(blob);
      return;
    } catch {
      // 读取失败时回退到浏览器方式。
    }
  }
  const objectUrl = window.URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = objectUrl;
  anchor.download = filename;
  anchor.style.display = 'none';
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => window.URL.revokeObjectURL(objectUrl), 10_000);
}

export const api = {
  health(): Promise<HealthInfo> {
    return request<HealthInfo>('/health');
  },

  getConfig(): Promise<AppConfig> {
    return request<AppConfig>('/config');
  },

  createSession(payload: CreateSessionPayload = {}): Promise<CreateSessionResponse> {
    return request<CreateSessionResponse>('/sessions', {
      method: 'POST',
      json: payload,
    });
  },

  listSessions(): Promise<SessionListResponse> {
    return request<SessionListResponse>('/sessions');
  },

  getSession(id: string): Promise<{ session: Session }> {
    return request<{ session: Session }>(`/sessions/${encodeURIComponent(id)}`);
  },

  updateSession(id: string, payload: UpdateSessionPayload): Promise<{ session: Session }> {
    return request<{ session: Session }>(`/sessions/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      json: payload,
    });
  },

  getMinutes(id: string): Promise<MinutesResponse> {
    return request<MinutesResponse>(`/sessions/${encodeURIComponent(id)}/minutes`);
  },

  getSessionPreview(id: string): Promise<DocumentPreview> {
    return request<DocumentPreview>(`/sessions/${encodeURIComponent(id)}/preview`);
  },

  refreshSummary(id: string): Promise<RefreshSummaryResult> {
    return request<RefreshSummaryResult>(
      `/sessions/${encodeURIComponent(id)}/refresh-summary`,
      { method: 'POST', json: {} },
    );
  },

  exportSession(id: string, engine: 'standard' | 'ai' = 'standard'): Promise<{ export: ExportFile }> {
    return request<{ export: ExportFile }>(`/sessions/${encodeURIComponent(id)}/export`, {
      method: 'POST',
      json: { format: 'html', engine },
    });
  },

  composeAiPreview(id: string, force = false): Promise<AiPreviewResponse> {
    return request<AiPreviewResponse>(`/sessions/${encodeURIComponent(id)}/ai-document/preview`, {
      method: 'POST',
      json: { force },
    });
  },

  getLlmSettings(): Promise<LlmSettings> {
    return request<LlmSettings>('/settings/llm');
  },

  updateLlmSettings(payload: LlmSettingsUpdate): Promise<LlmSettings> {
    return request<LlmSettings>('/settings/llm', { method: 'PUT', json: payload });
  },

  testLlmSettings(): Promise<LlmTestResult> {
    return request<LlmTestResult>('/settings/llm/test', { method: 'POST', json: {} });
  },

  fetchAttachmentBlob(attachmentId: string): Promise<Blob> {
    return request<Blob>(`/attachments/${encodeURIComponent(attachmentId)}/content`, {
      blob: true,
    });
  },

  async uploadFile(
    file: File,
    usageMode: ImageUsageMode = 'auto',
  ): Promise<{ attachment: UploadAttachment }> {
    const form = new FormData();
    form.append('file', file, file.name || 'file');
    form.append('usage_mode', usageMode);
    return request<{ attachment: UploadAttachment }>('/uploads', { method: 'POST', form });
  },

  postMessage(payload: NewMessagePayload): Promise<MessageSendResult> {
    return request<MessageSendResult>('/messages', { method: 'POST', json: payload });
  },

  listMessages(sessionId?: string, limit = 100): Promise<MessageListResponse> {
    const params = new URLSearchParams();
    params.set('limit', String(limit));
    if (sessionId) params.set('session_id', sessionId);
    return request<MessageListResponse>(`/messages?${params.toString()}`);
  },

  setMessageLabels(messageId: string, labels: string[]): Promise<{ message: ChatMessage }> {
    return request<{ message: ChatMessage }>(`/messages/${encodeURIComponent(messageId)}/labels`, {
      method: 'PUT',
      json: { labels },
    });
  },

  importUrl(payload: UrlImportPayload): Promise<UrlImportResult> {
    return request<UrlImportResult>('/import/url', {
      method: 'POST',
      json: {
        url: payload.url,
        session_id: payload.session_id ?? null,
        title: payload.title ?? null,
      },
    });
  },

  getDiagnostics(): Promise<Diagnostics> {
    return request<Diagnostics>('/diagnostics');
  },

  /** 下载会话 JSONL 备份（含附件）并触发浏览器保存，返回实际使用的文件名。 */
  downloadSessionJsonl(sessionId: string, includeFiles = true): Promise<string> {
    const params = new URLSearchParams();
    params.set('include_files', includeFiles ? '1' : '0');
    return fetchBlobUrl(
      resolveApiUrl(
        `/sessions/${encodeURIComponent(sessionId)}/export/jsonl?${params.toString()}`,
      ),
      'whimnote-会话备份.jsonl',
    );
  },

  /** 导入 JSONL 会话备份（默认导入为归档会话；不自动切换当前会话）。 */
  importSessionJsonl(
    text: string,
    options: JsonlImportOptions = {},
  ): Promise<JsonlImportResult> {
    const params = new URLSearchParams();
    params.set('activate', options.activate ? '1' : '0');
    params.set('archive_current', options.archiveCurrent ? '1' : '0');
    return request<JsonlImportResult>(`/sessions/import?${params.toString()}`, {
      method: 'POST',
      textBody: text,
      contentType: 'application/x-ndjson',
    });
  },

  /** 应用级 SSE 事件订阅（自动重连 / 续传；免鉴权 fetch 流）。 */
  subscribeEvents(options: EventStreamSubscribeOptions): EventStreamHandle {
    return subscribeEventsRaw({
      ...options,
      endpoint: options.endpoint ?? `${API_BASE}/events`,
    });
  },

  // ===== v0.6：今日 / 事务 / 提醒 / 日程 / 记忆 / 回忆 / 收件箱 / 变更集 / 助理 =====

  getToday(date?: string): Promise<TodayData> {
    const query = date ? `?date=${encodeURIComponent(date)}` : '';
    return request<TodayData>(`/today${query}`);
  },

  getBriefings(kind?: string, limit = 30): Promise<{ briefings: Briefing[] }> {
    const params = new URLSearchParams();
    if (kind) params.set('kind', kind);
    params.set('limit', String(limit));
    return request<{ briefings: Briefing[] }>(`/briefings?${params.toString()}`);
  },

  createBriefing(payload: { kind?: 'daily' | 'weekly' | string; date?: string; force?: boolean } = {}): Promise<{ briefing: Briefing }> {
    return request<{ briefing: Briefing }>('/briefings', { method: 'POST', json: payload });
  },

  listTasks(view?: string): Promise<{ tasks: Task[] }> {
    const query = view ? `?view=${encodeURIComponent(view)}` : '';
    return request<{ tasks: Task[] }>(`/tasks${query}`);
  },

  createTask(payload: TaskInput): Promise<TaskMutationResponse> {
    return request<TaskMutationResponse>('/tasks', { method: 'POST', json: payload });
  },

  updateTask(id: string, patch: TaskPatch): Promise<TaskMutationResponse> {
    return request<TaskMutationResponse>(`/tasks/${encodeURIComponent(id)}`, { method: 'PATCH', json: patch });
  },

  completeTask(id: string): Promise<TaskMutationResponse> {
    return request<TaskMutationResponse>(`/tasks/${encodeURIComponent(id)}/complete`, { method: 'POST', json: {} });
  },

  deleteTask(id: string): Promise<TaskMutationResponse> {
    return request<TaskMutationResponse>(`/tasks/${encodeURIComponent(id)}`, { method: 'DELETE' });
  },

  listReminders(status?: string): Promise<{ reminders: Reminder[] }> {
    const query = status ? `?status=${encodeURIComponent(status)}` : '';
    return request<{ reminders: Reminder[] }>(`/reminders${query}`);
  },

  createReminder(payload: ReminderInput): Promise<{ reminder: Reminder }> {
    return request<{ reminder: Reminder }>('/reminders', { method: 'POST', json: payload });
  },

  updateReminder(id: string, patch: ReminderPatch): Promise<{ reminder: Reminder }> {
    return request<{ reminder: Reminder }>(`/reminders/${encodeURIComponent(id)}`, { method: 'PATCH', json: patch });
  },

  snoozeReminder(id: string, options: { minutes?: number; until?: number } = {}): Promise<{ reminder: Reminder }> {
    return request<{ reminder: Reminder }>(`/reminders/${encodeURIComponent(id)}/snooze`, { method: 'POST', json: options });
  },

  doneReminder(id: string): Promise<{ reminder: Reminder }> {
    return request<{ reminder: Reminder }>(`/reminders/${encodeURIComponent(id)}/done`, { method: 'POST', json: {} });
  },

  deleteReminder(id: string): Promise<{ reminder: Reminder }> {
    return request<{ reminder: Reminder }>(`/reminders/${encodeURIComponent(id)}`, { method: 'DELETE' });
  },

  listCalendarEvents(range: { from?: number; to?: number } = {}): Promise<{ events: CalendarEvent[] }> {
    const params = new URLSearchParams();
    if (typeof range.from === 'number') params.set('from', String(range.from));
    if (typeof range.to === 'number') params.set('to', String(range.to));
    const query = params.toString();
    return request<{ events: CalendarEvent[] }>(`/calendar/events${query ? `?${query}` : ''}`);
  },

  createCalendarEvent(payload: CalendarEventInput): Promise<CalendarMutationResponse> {
    return request<CalendarMutationResponse>('/calendar/events', { method: 'POST', json: payload });
  },

  updateCalendarEvent(id: string, patch: CalendarEventPatch): Promise<CalendarMutationResponse> {
    return request<CalendarMutationResponse>(`/calendar/events/${encodeURIComponent(id)}`, { method: 'PATCH', json: patch });
  },

  deleteCalendarEvent(id: string): Promise<{ event: CalendarEvent }> {
    return request<{ event: CalendarEvent }>(`/calendar/events/${encodeURIComponent(id)}`, { method: 'DELETE' });
  },

  /** 下载本地日历 ICS 并触发保存，返回文件名。 */
  downloadCalendarIcs(range: { from?: number; to?: number } = {}): Promise<string> {
    const params = new URLSearchParams();
    if (typeof range.from === 'number') params.set('from', String(range.from));
    if (typeof range.to === 'number') params.set('to', String(range.to));
    const query = params.toString();
    return fetchBlobUrl(resolveApiUrl(`/calendar/export.ics${query ? `?${query}` : ''}`), 'whimnote.ics');
  },

  listMemories(params: { status?: string; subject?: string; q?: string } = {}): Promise<{ memories: MemoryItem[] }> {
    const search = new URLSearchParams();
    if (params.status) search.set('status', params.status);
    if (params.subject) search.set('subject', params.subject);
    if (params.q) search.set('q', params.q);
    const query = search.toString();
    return request<{ memories: MemoryItem[] }>(`/memory${query ? `?${query}` : ''}`);
  },

  createMemory(payload: MemoryInput): Promise<{ memory: MemoryItem }> {
    return request<{ memory: MemoryItem }>('/memory', { method: 'POST', json: payload });
  },

  updateMemory(id: string, patch: MemoryPatch): Promise<{ memory: MemoryItem }> {
    return request<{ memory: MemoryItem }>(`/memory/${encodeURIComponent(id)}`, { method: 'PATCH', json: patch });
  },

  deleteMemory(id: string): Promise<{ memory: MemoryItem }> {
    return request<{ memory: MemoryItem }>(`/memory/${encodeURIComponent(id)}`, { method: 'DELETE' });
  },

  recall(payload: RecallPayload): Promise<RecallResult> {
    return request<RecallResult>('/recall', { method: 'POST', json: payload });
  },

  searchRecords(q: string, options: { types?: string[]; limit?: number } = {}): Promise<SearchResponse> {
    const params = new URLSearchParams();
    params.set('q', q);
    if (options.types && options.types.length > 0) params.set('types', options.types.join(','));
    if (typeof options.limit === 'number') params.set('limit', String(options.limit));
    return request<SearchResponse>(`/search?${params.toString()}`);
  },

  getSearchStats(): Promise<SearchStats> {
    return request<SearchStats>('/search/stats');
  },

  rebuildSearchIndex(): Promise<{ indexed?: number; [key: string]: unknown }> {
    return request<{ indexed?: number; [key: string]: unknown }>('/search/rebuild', { method: 'POST', json: {} });
  },

  getInbox(state = 'new', limit = 50): Promise<{ items: InboxItem[] }> {
    const params = new URLSearchParams();
    params.set('state', state);
    params.set('limit', String(limit));
    return request<{ items: InboxItem[] }>(`/inbox?${params.toString()}`);
  },

  captureInbox(text: string): Promise<{ message: InboxMessage }> {
    return request<{ message: InboxMessage }>('/inbox', { method: 'POST', json: { text } });
  },

  keepInbox(messageId: string): Promise<{ message: InboxMessage }> {
    return request<{ message: InboxMessage }>(`/inbox/${encodeURIComponent(messageId)}/keep`, { method: 'POST', json: {} });
  },

  archiveInbox(messageId: string): Promise<{ message: InboxMessage }> {
    return request<{ message: InboxMessage }>(`/inbox/${encodeURIComponent(messageId)}/archive`, { method: 'POST', json: {} });
  },

  listChanges(params: { status?: string; origin?: string; message_id?: string; limit?: number } = {}): Promise<{ changes: Change[] }> {
    const search = new URLSearchParams();
    if (params.status) search.set('status', params.status);
    if (params.origin) search.set('origin', params.origin);
    if (params.message_id) search.set('message_id', params.message_id);
    if (typeof params.limit === 'number') search.set('limit', String(params.limit));
    const query = search.toString();
    return request<{ changes: Change[] }>(`/changes${query ? `?${query}` : ''}`);
  },

  getChange(id: string): Promise<{ change: Change }> {
    return request<{ change: Change }>(`/changes/${encodeURIComponent(id)}`);
  },

  confirmChange(id: string): Promise<{ change: Change }> {
    return request<{ change: Change }>(`/changes/${encodeURIComponent(id)}/confirm`, { method: 'POST', json: {} });
  },

  rejectChange(id: string): Promise<{ change: Change }> {
    return request<{ change: Change }>(`/changes/${encodeURIComponent(id)}/reject`, { method: 'POST', json: {} });
  },

  undoChange(id: string): Promise<{ change: Change }> {
    return request<{ change: Change }>(`/changes/${encodeURIComponent(id)}/undo`, { method: 'POST', json: {} });
  },

  listAgentThreads(kind = 'assistant'): Promise<AgentThreadsResponse> {
    return request<AgentThreadsResponse>(`/agent/threads?kind=${encodeURIComponent(kind)}`);
  },

  createAgentThread(title?: string): Promise<{ thread: { id: string; [key: string]: unknown } }> {
    return request<{ thread: { id: string; [key: string]: unknown } }>('/agent/threads', {
      method: 'POST',
      json: title ? { title } : {},
    });
  },

  getAgentThread(id: string): Promise<AgentThreadDetailResponse> {
    return request<AgentThreadDetailResponse>(`/agent/threads/${encodeURIComponent(id)}`);
  },

  postAgentTurn(payload: AgentTurnPayload): Promise<AgentTurnResponse> {
    return request<AgentTurnResponse>('/agent/turns', { method: 'POST', json: payload });
  },

  /** 把一场纪要最新总结的 action_items 一键转为任务/等待事项（applied，可撤销）。 */
  importSessionActionItems(sessionId: string): Promise<{ change: Change; imported: number; skipped: number }> {
    return request<{ change: Change; imported: number; skipped: number }>(
      `/sessions/${encodeURIComponent(sessionId)}/action-items/import`,
      { method: 'POST', json: {} },
    );
  },
};

export type EventStreamSubscribeOptions = EventStreamOptions;

const DEFAULT_DOWNLOAD_FILENAME = 'whimnote-纪要.md';

/** 拉取 blob 并触发保存；集中处理错误消息（免鉴权）。 */
async function fetchBlobUrl(url: string, fallbackName: string): Promise<string> {
  let response: Response;
  try {
    response = await fetch(url);
  } catch {
    throw new ApiError('下载失败：无法连接后端服务。');
  }

  if (!response.ok) {
    const parsed = await readError(response);
    throw new ApiError(parsed.message, response.status, parsed.code);
  }

  const blob = await response.blob();
  const filename =
    parseFilenameFromDisposition(response.headers.get('content-disposition')) ||
    fallbackName ||
    DEFAULT_DOWNLOAD_FILENAME;
  triggerDownload(blob, filename);
  return filename;
}

/** 下载导出文件并触发浏览器保存，返回实际使用的文件名。 */
export async function downloadExportFile(file: ExportFile): Promise<string> {
  const url = resolveApiUrl(
    file.download_url && file.download_url.trim()
      ? file.download_url
      : `/exports/${encodeURIComponent(String(file.id))}/download`,
  );
  return fetchBlobUrl(url, file.filename || DEFAULT_DOWNLOAD_FILENAME);
}

export function sortMessagesForDisplay(items: ChatMessage[]): ChatMessage[] {
  return [...items].sort((a, b) => {
    if (a.seq !== b.seq) return a.seq - b.seq;
    return a.id.localeCompare(b.id);
  });
}

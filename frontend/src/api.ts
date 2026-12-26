// 统一 API 访问层：所有请求都带 Authorization: Bearer <token>；401 时清除本地 token 并交由 App 回到口令页。
import type {
  AiPreviewResponse,
  AppConfig,
  ImageUsageMode,
  ChatMessage,
  CreateSessionPayload,
  CreateSessionResponse,
  Diagnostics,
  DocumentPreview,
  ExportFile,
  HealthInfo,
  JsonlImportOptions,
  JsonlImportResult,
  LlmSettings,
  LlmSettingsUpdate,
  LlmTestResult,
  MessageListResponse,
  MessageSendResult,
  MinutesResponse,
  NewMessagePayload,
  RefreshSummaryResult,
  Session,
  SessionListResponse,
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

const API_BASE = '/api';
export const TOKEN_STORAGE_KEY = 'whimnote_token';

let accessToken: string | null = null;
let unauthorizedHandler: (() => void) | null = null;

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

export function getStoredToken(): string | null {
  try {
    return window.localStorage.getItem(TOKEN_STORAGE_KEY);
  } catch {
    return null;
  }
}

export function setAccessToken(token: string | null): void {
  accessToken = token;
}

export function persistToken(token: string): void {
  try {
    window.localStorage.setItem(TOKEN_STORAGE_KEY, token);
  } catch {
    // 本地存储不可用时仅保留内存中的 token。
  }
}

export function clearStoredToken(): void {
  accessToken = null;
  try {
    window.localStorage.removeItem(TOKEN_STORAGE_KEY);
  } catch {
    // ignore
  }
}

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler;
}

function triggerUnauthorized(): void {
  clearStoredToken();
  unauthorizedHandler?.();
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  json?: unknown;
  form?: FormData;
  /** 直接发送文本请求体（JSONL 导入等）。 */
  textBody?: string;
  contentType?: string;
  auth?: boolean;
  token?: string | null;
  blob?: boolean;
}

interface ParsedError {
  message: string;
  code?: string;
}

const STATUS_FALLBACK: Record<number, string> = {
  400: '请求无效，请检查输入后重试。',
  401: '口令无效或已失效，请重新输入。',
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
  const useAuth = options.auth !== false;
  const token = options.token !== undefined ? options.token : accessToken;

  const headers: Record<string, string> = { Accept: 'application/json' };
  if (useAuth && token) headers.Authorization = `Bearer ${token}`;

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
    if (response.status === 401) {
      triggerUnauthorized();
      throw new ApiError('口令无效或已失效，请重新输入。', 401, 'unauthorized');
    }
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
  if (path.startsWith('/api')) return path;
  return path.startsWith('/') ? `${API_BASE}${path}` : `${API_BASE}/${path}`;
}

function authHeader(): Record<string, string> {
  return accessToken ? { Authorization: `Bearer ${accessToken}` } : {};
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
    return request<HealthInfo>('/health', { auth: false });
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

  /** 应用级 SSE 事件订阅（自动重连 / 续传；401 走既有 unauthorized 处理）。 */
  subscribeEvents(options: EventStreamSubscribeOptions): EventStreamHandle {
    return subscribeEventsRaw({
      ...options,
      getToken: () => accessToken,
      onUnauthorized: triggerUnauthorized,
    });
  },
};

export type EventStreamSubscribeOptions = Omit<
  EventStreamOptions,
  'getToken' | 'onUnauthorized'
>;

const DEFAULT_DOWNLOAD_FILENAME = 'whimnote-纪要.md';

/** 带 Bearer 拉取 blob 并触发保存；集中处理 401 与错误消息。 */
async function fetchBlobUrl(url: string, fallbackName: string): Promise<string> {
  let response: Response;
  try {
    response = await fetch(url, { headers: authHeader() });
  } catch {
    throw new ApiError('下载失败：无法连接后端服务。');
  }

  if (!response.ok) {
    if (response.status === 401) {
      triggerUnauthorized();
      throw new ApiError('口令无效或已失效，请重新输入。', 401, 'unauthorized');
    }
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

/** 带鉴权下载导出文件并触发浏览器保存，返回实际使用的文件名。 */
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

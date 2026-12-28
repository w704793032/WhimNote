// 行程工作台 API 访问层（免口令；全部走 /api/trips/*、/api/changes/*、/api/amap/status）。
// 不依赖共享 api.ts / types.ts，避免与 SPA 壳的并行改动互相耦合。
import { asRecord, isAbortError, normalizeItinerary } from './trip-utils';
import type {
  AmapStatus,
  ChangeSet,
  ItineraryOperation,
  Trip,
  TripCreatePayload,
  TripCreateResponse,
  TripDetail,
  TripMutationResponse,
  TripRetryResponse,
  TripThreadMessage,
  TripUpdatePayload,
  TripVersion,
} from './trip-types';

export type TripExportFormat = 'ics' | 'html' | 'md';

// 与外壳 api.ts 一致：运行时按当前路径推导，兼容本机根路径与 /whimnote/ 子路径。
function computeAppBase(): string {
  if (typeof window === 'undefined') return '';
  const path = window.location.pathname || '/';
  if (path.endsWith('/')) return path.replace(/\/+$/, '');
  const slash = path.lastIndexOf('/');
  const last = slash >= 0 ? path.slice(slash + 1) : path;
  if (last.includes('.')) return slash > 0 ? path.slice(0, slash) : '';
  return path.replace(/\/+$/, '');
}
const APP_BASE = computeAppBase();
const API_BASE = `${APP_BASE}/api`;

export class TripApiError extends Error {
  readonly status: number;

  constructor(message: string, status = 0) {
    super(message);
    this.name = 'TripApiError';
    this.status = status;
  }
}

export function tripErrorMessage(error: unknown): string {
  if (error instanceof TripApiError) return error.message;
  if (error instanceof Error && error.message) return error.message;
  return '操作失败，请稍后重试。';
}

const STATUS_FALLBACK: Record<number, string> = {
  400: '请求无效，请检查输入后重试。',
  401: '请求未授权。',
  403: '没有访问权限。',
  404: '请求的行程或资源不存在。',
  405: '该接口暂不可用，请确认后端版本。',
  409: '操作冲突，请刷新后重试。',
  422: '请求参数不合法，请检查输入。',
  429: '请求过于频繁，请稍后再试。',
  500: '服务内部错误，请稍后重试。',
  502: '服务暂时不可用，请稍后重试。',
  503: '服务暂时不可用，请稍后重试。',
};

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'DELETE';
  json?: unknown;
  signal?: AbortSignal;
}

function extractErrorMessage(data: unknown): string | null {
  if (!data || typeof data !== 'object') return null;
  const rec = data as Record<string, unknown>;
  const detail = rec.detail;
  if (typeof detail === 'string' && detail.trim()) return detail.trim();
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        if (item && typeof item === 'object') {
          const entry = item as Record<string, unknown>;
          const msg = typeof entry.msg === 'string' ? entry.msg : '';
          const loc = Array.isArray(entry.loc) ? entry.loc.join('.') : '';
          return msg ? (loc ? loc + ': ' + msg : msg) : '';
        }
        return typeof item === 'string' ? item : '';
      })
      .filter(Boolean);
    if (messages.length) return messages.join('；');
    return '请求参数不合法，请检查输入。';
  }
  const error = rec.error;
  if (typeof error === 'string' && error.trim()) return error.trim();
  if (error && typeof error === 'object') {
    const nested = error as Record<string, unknown>;
    if (typeof nested.message === 'string' && nested.message.trim()) return nested.message.trim();
  }
  if (typeof rec.message === 'string' && rec.message.trim()) return rec.message.trim();
  return null;
}

async function readError(response: Response): Promise<string> {
  const fallback = STATUS_FALLBACK[response.status] ?? '请求失败（HTTP ' + response.status + '）。';
  try {
    const text = (await response.text()).trim();
    if (!text || text.startsWith('<')) return fallback;
    try {
      return extractErrorMessage(JSON.parse(text)) ?? fallback;
    } catch {
      return text.length > 200 ? text.slice(0, 200) + '…' : text;
    }
  } catch {
    return fallback;
  }
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  let body: BodyInit | undefined;
  if (options.json !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(options.json);
  }
  let response: Response;
  try {
    response = await fetch(API_BASE + path, {
      method: options.method ?? (body !== undefined ? 'POST' : 'GET'),
      headers,
      body,
      signal: options.signal,
      cache: 'no-store',
    });
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new TripApiError('无法连接后端服务（127.0.0.1:8000），请确认本机服务已启动。');
  }
  if (!response.ok) throw new TripApiError(await readError(response), response.status);
  if (response.status === 204) return undefined as T;
  const text = await response.text();
  if (!text) return undefined as T;
  try {
    return JSON.parse(text) as T;
  } catch {
    return text as unknown as T;
  }
}

function pickTrip(data: unknown): Trip {
  const rec = asRecord(data);
  if (rec.trip && typeof rec.trip === 'object' && !Array.isArray(rec.trip)) return rec.trip as Trip;
  return data as Trip;
}

/* ------------------------------ 行程 ------------------------------ */

export async function listTrips(status?: string | null, signal?: AbortSignal): Promise<Trip[]> {
  const query = status ? '?status=' + encodeURIComponent(status) : '';
  const data = await request<unknown>('/trips' + query, { signal });
  const rec = asRecord(data);
  const raw = Array.isArray(data) ? data : Array.isArray(rec.trips) ? rec.trips : [];
  return raw.filter((entry): entry is Trip => Boolean(entry) && typeof entry === 'object' && typeof (entry as Trip).id === 'string');
}

export async function getTripDetail(id: string, signal?: AbortSignal): Promise<TripDetail> {
  const data = await request<unknown>('/trips/' + encodeURIComponent(id), { signal });
  const rec = asRecord(data);
  const trip = pickTrip(data);
  if (!trip || typeof trip.id !== 'string') throw new TripApiError('后端返回的行程数据格式异常。');
  const rawVersions = Array.isArray(rec.versions) ? rec.versions : [];
  const versions: TripVersion[] = rawVersions
    .map((entry, index) => {
      const versionRec = asRecord(entry);
      const numberOf = Number(versionRec.version);
      return {
        ...versionRec,
        version: Number.isFinite(numberOf) && numberOf > 0 ? Math.floor(numberOf) : index + 1,
      } as TripVersion;
    })
    .sort((a, b) => b.version - a.version);
  const itinerary = normalizeItinerary(rec.itinerary);
  return {
    trip,
    itinerary,
    versions,
    thread_id: typeof rec.thread_id === 'string' && rec.thread_id.trim() ? rec.thread_id.trim() : null,
  };
}

export async function createTrip(payload: TripCreatePayload): Promise<TripCreateResponse> {
  const data = await request<unknown>('/trips', { method: 'POST', json: payload });
  const rec = asRecord(data);
  const trip = pickTrip(data);
  if (!trip || typeof trip.id !== 'string') throw new TripApiError('后端未返回新建的行程。');
  return {
    trip,
    thread_id: typeof rec.thread_id === 'string' ? rec.thread_id : null,
    job_id: typeof rec.job_id === 'string' ? rec.job_id : null,
  };
}

export async function updateTrip(id: string, payload: TripUpdatePayload): Promise<Trip> {
  const data = await request<unknown>('/trips/' + encodeURIComponent(id), { method: 'PATCH', json: payload });
  return pickTrip(data);
}

export async function archiveTrip(id: string): Promise<Trip> {
  const data = await request<unknown>('/trips/' + encodeURIComponent(id) + '/archive', { method: 'POST', json: {} });
  return pickTrip(data);
}

export async function retryTripPlan(id: string): Promise<TripRetryResponse> {
  const data = await request<unknown>('/trips/' + encodeURIComponent(id) + '/retry-plan', { method: 'POST', json: {} });
  const rec = asRecord(data);
  return {
    trip: pickTrip(data),
    job_id: typeof rec.job_id === 'string' ? rec.job_id : null,
  };
}

function normalizeMutationResponse(data: unknown): TripMutationResponse {
  const rec = asRecord(data);
  const rawVersion = rec.version;
  const versionNumber = rawVersion === null || rawVersion === undefined ? null : Number(rawVersion);
  const rawNotes = rec.notes;
  const notes = Array.isArray(rawNotes)
    ? rawNotes.filter((entry): entry is string => typeof entry === 'string' && entry.trim().length > 0)
    : typeof rawNotes === 'string' && rawNotes.trim()
      ? [rawNotes.trim()]
      : [];
  const rawOps = Array.isArray(rec.operations) ? rec.operations : [];
  const operations = rawOps.filter(
    (entry): entry is ItineraryOperation => Boolean(entry) && typeof entry === 'object' && !Array.isArray(entry),
  );
  const rawChanges = Array.isArray(rec.change_sets) ? rec.change_sets : [];
  const changeSets = rawChanges.filter(
    (entry): entry is ChangeSet => Boolean(entry) && typeof entry === 'object' && typeof (entry as ChangeSet).id === 'string',
  );
  return {
    ...rec,
    reply: typeof rec.reply === 'string' ? rec.reply : '',
    trip: rec.trip && typeof rec.trip === 'object' && !Array.isArray(rec.trip) ? (rec.trip as Trip) : undefined,
    itinerary: 'itinerary' in rec ? normalizeItinerary(rec.itinerary) : undefined,
    version: versionNumber !== null && Number.isFinite(versionNumber) ? versionNumber : null,
    operations,
    notes,
    change_sets: changeSets,
    thread_id: typeof rec.thread_id === 'string' ? rec.thread_id : null,
  };
}

export async function chatTrip(id: string, message: string): Promise<TripMutationResponse> {
  const data = await request<unknown>('/trips/' + encodeURIComponent(id) + '/chat', {
    method: 'POST',
    json: { message },
  });
  return normalizeMutationResponse(data);
}

export async function undoTrip(id: string): Promise<TripMutationResponse> {
  const data = await request<unknown>('/trips/' + encodeURIComponent(id) + '/undo', { method: 'POST', json: {} });
  return normalizeMutationResponse(data);
}

export async function restoreTrip(id: string, version: number): Promise<TripMutationResponse> {
  const data = await request<unknown>('/trips/' + encodeURIComponent(id) + '/restore', {
    method: 'POST',
    json: { version },
  });
  return normalizeMutationResponse(data);
}

/* ------------------------------ 加入日历 / change_set ------------------------------ */

export async function applyTripToCalendar(
  id: string,
  payload: { version?: number; days?: number[] } = {},
): Promise<ChangeSet> {
  const data = await request<unknown>('/trips/' + encodeURIComponent(id) + '/apply-to-calendar', {
    method: 'POST',
    json: payload,
  });
  const rec = asRecord(data);
  const change = rec.change && typeof rec.change === 'object' ? rec.change : data;
  // 注意：无差异时后端会返回 {id: null, status: "applied", items: [], summary_md} 的虚拟 no-op 变更单；
  // 这里不把 id 缺失当作错误，由调用方根据 id 是否存在决定展示「已在日历中」提示。
  if (!change || typeof change !== 'object' || Array.isArray(change)) {
    throw new TripApiError('后端未返回待确认的变更单，请稍后重试。');
  }
  return change as ChangeSet;
}

export async function listChanges(
  params: { status?: string; origin?: string; limit?: number } = {},
): Promise<ChangeSet[]> {
  const search = new URLSearchParams();
  if (params.status) search.set('status', params.status);
  if (params.origin) search.set('origin', params.origin);
  if (params.limit) search.set('limit', String(params.limit));
  const query = search.toString();
  const data = await request<unknown>('/changes' + (query ? '?' + query : ''));
  const rec = asRecord(data);
  const raw = Array.isArray(data) ? data : Array.isArray(rec.changes) ? rec.changes : [];
  return raw.filter(
    (entry): entry is ChangeSet => Boolean(entry) && typeof entry === 'object' && typeof (entry as ChangeSet).id === 'string',
  );
}

async function changeAction(id: string, action: 'confirm' | 'reject' | 'undo'): Promise<ChangeSet> {
  const data = await request<unknown>('/changes/' + encodeURIComponent(id) + '/' + action, {
    method: 'POST',
    json: {},
  });
  const rec = asRecord(data);
  const change = rec.change && typeof rec.change === 'object' ? rec.change : data;
  if (!change || typeof change !== 'object' || typeof (change as ChangeSet).id !== 'string') {
    throw new TripApiError('后端未返回变更结果，请刷新后重试。');
  }
  return change as ChangeSet;
}

export function confirmChange(id: string): Promise<ChangeSet> {
  return changeAction(id, 'confirm');
}

export function rejectChange(id: string): Promise<ChangeSet> {
  return changeAction(id, 'reject');
}

export function undoChange(id: string): Promise<ChangeSet> {
  return changeAction(id, 'undo');
}

/* ------------------------------ 导出 ------------------------------ */

function parseFilename(header: string | null): string | null {
  if (!header) return null;
  try {
    const utf8 = /filename\*=UTF-8''([^;]+)/i.exec(header);
    if (utf8?.[1]) return decodeURIComponent(utf8[1].trim().replace(/^"|"$/g, ''));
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
  const url = window.URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  anchor.style.display = 'none';
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => window.URL.revokeObjectURL(url), 10_000);
}

/** 下载行程导出文件（ics/html/md），返回浏览器保存时使用的文件名。 */
export async function exportTrip(id: string, format: TripExportFormat): Promise<string> {
  let response: Response;
  try {
    response = await fetch(API_BASE + '/trips/' + encodeURIComponent(id) + '/export?format=' + format, {
      headers: { Accept: '*/*' },
      cache: 'no-store',
    });
  } catch {
    throw new TripApiError('导出失败：无法连接后端服务。');
  }
  if (!response.ok) throw new TripApiError(await readError(response), response.status);
  const blob = await response.blob();
  const fallback = 'whimnote-trip-' + id.slice(0, 8) + '.' + format;
  const filename = parseFilename(response.headers.get('content-disposition')) || fallback;
  triggerDownload(blob, filename);
  return filename;
}

/* ------------------------------ 地图 / 历史线程（可选增强） ------------------------------ */

export async function getAmapStatus(signal?: AbortSignal): Promise<AmapStatus> {
  const data = await request<unknown>('/amap/status', { signal });
  const rec = asRecord(data);
  const jsKey = typeof rec.js_key === 'string' ? rec.js_key.trim() : '';
  return { configured: rec.configured === true, js_key: jsKey || null };
}

/**
 * 可选：读取 trip 对应 agent_thread 的历史消息（GET /api/agent/threads/{id}）。
 * 后端未提供或结构不符时返回 null，由界面回退到版本记录；不视为错误。
 */
export async function getTripThreadMessages(
  threadId: string,
  signal?: AbortSignal,
): Promise<TripThreadMessage[] | null> {
  try {
    const data = await request<unknown>('/agent/threads/' + encodeURIComponent(threadId), { signal });
    const rec = asRecord(data);
    if (!Array.isArray(rec.messages)) return null;
    return rec.messages.filter(
      (entry): entry is TripThreadMessage => Boolean(entry) && typeof entry === 'object',
    );
  } catch (error) {
    if (isAbortError(error)) throw error;
    return null;
  }
}


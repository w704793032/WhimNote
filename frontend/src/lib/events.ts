// SSE 事件流：fetch + ReadableStream（Authorization: Bearer 走请求头，口令不进 URL），
// 解析 id/event/data 帧；断线按 1s→2s→4s→8s→10s 退避自动重连，并用 Last-Event-ID / since_id 续传。
import type { EventStreamState, ServerEvent } from '../types';

export interface EventStreamOptions {
  /** 只订阅某个会话的事件；不传则订阅应用级全部事件。 */
  sessionId?: string | null;
  /** 首次连接时从该事件 id 之后开始回放（通常不传；重连用内部记录的上次 id）。 */
  sinceId?: number;
  onEvent: (event: ServerEvent) => void;
  onStateChange?: (state: EventStreamState) => void;
  /** 由 API 层注入：从内存读取口令（不要读 URL / localStorage 之外的来源）。 */
  getToken?: () => string | null;
  /** 由 API 层注入：401 时清理口令并回到登录页。 */
  onUnauthorized?: () => void;
  fetchImpl?: typeof fetch;
  endpoint?: string;
}

export interface EventStreamHandle {
  close: () => void;
}

const RECONNECT_BASE_MS = 1000;
const RECONNECT_MAX_MS = 10000;
const CONNECT_TIMEOUT_MS = 15000;

async function consumeEventStream(
  body: ReadableStream<Uint8Array>,
  onFrame: (lines: string[]) => void,
): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';
  let frameLines: string[] = [];

  const pushLine = (line: string) => {
    const cleaned = line.endsWith('\r') ? line.slice(0, -1) : line;
    if (cleaned === '') {
      if (frameLines.length > 0) {
        onFrame(frameLines);
        frameLines = [];
      }
      return;
    }
    frameLines.push(cleaned);
  };

  const feed = (chunk: string) => {
    buffer += chunk;
    let newline = buffer.indexOf('\n');
    while (newline >= 0) {
      pushLine(buffer.slice(0, newline));
      buffer = buffer.slice(newline + 1);
      newline = buffer.indexOf('\n');
    }
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      if (value && value.length > 0) feed(decoder.decode(value, { stream: true }));
    }
    feed(decoder.decode());
    if (buffer.length > 0) {
      pushLine(buffer);
      buffer = '';
    }
    if (frameLines.length > 0) {
      onFrame(frameLines);
      frameLines = [];
    }
  } finally {
    try {
      reader.releaseLock();
    } catch {
      // reader 可能已因 abort 释放；忽略。
    }
  }
}

export function subscribeEvents(options: EventStreamOptions): EventStreamHandle {
  const fetchImpl = options.fetchImpl ?? fetch;
  const endpoint = options.endpoint ?? '/api/events';
  let closed = false;
  let controller: AbortController | null = null;
  let retryTimer: number | null = null;
  let attempt = 0;
  let lastEventId =
    typeof options.sinceId === 'number' && Number.isFinite(options.sinceId) && options.sinceId > 0
      ? Math.floor(options.sinceId)
      : 0;

  const setState = (state: EventStreamState) => {
    options.onStateChange?.(state);
  };

  const parseFrame = (lines: string[]): void => {
    let dataParts: string[] = [];
    let eventType = '';
    let frameId: number | null = null;
    for (const rawLine of lines) {
      if (!rawLine || rawLine.startsWith(':')) continue;
      const colon = rawLine.indexOf(':');
      const field = colon >= 0 ? rawLine.slice(0, colon) : rawLine;
      let value = colon >= 0 ? rawLine.slice(colon + 1) : '';
      if (value.startsWith(' ')) value = value.slice(1);
      if (field === 'data') dataParts.push(value);
      else if (field === 'event') eventType = value;
      else if (field === 'id') {
        const parsed = Number.parseInt(value, 10);
        if (Number.isFinite(parsed) && parsed >= 0) frameId = parsed;
      }
    }
    if (dataParts.length === 0) return;
    let payload: unknown = null;
    try {
      payload = JSON.parse(dataParts.join('\n'));
    } catch {
      return;
    }
    const record =
      payload && typeof payload === 'object' && !Array.isArray(payload)
        ? (payload as Record<string, unknown>)
        : {};
    const payloadId =
      typeof record.id === 'number' && Number.isFinite(record.id) ? record.id : null;
    const eventId = payloadId ?? frameId ?? lastEventId;
    const data =
      record.data && typeof record.data === 'object' && !Array.isArray(record.data)
        ? (record.data as Record<string, unknown>)
        : {};
    const event: ServerEvent = {
      id: eventId,
      type:
        typeof record.type === 'string' && record.type.length > 0
          ? record.type
          : eventType || 'message',
      session_id:
        typeof record.session_id === 'string' && record.session_id.length > 0
          ? record.session_id
          : null,
      ts: typeof record.ts === 'number' ? record.ts : Math.floor(Date.now() / 1000),
      data,
    };
    if (eventId > lastEventId) lastEventId = eventId;
    options.onEvent(event);
  };

  const scheduleReconnect = () => {
    if (closed) return;
    attempt = Math.min(attempt + 1, 20);
    const delay = Math.min(
      RECONNECT_MAX_MS,
      RECONNECT_BASE_MS * 2 ** Math.min(attempt - 1, 4),
    );
    setState('reconnecting');
    retryTimer = window.setTimeout(() => {
      retryTimer = null;
      void connect();
    }, delay);
  };

  const connect = async (): Promise<void> => {
    if (closed) return;
    controller = new AbortController();
    const signal = controller.signal;
    const params = new URLSearchParams();
    if (options.sessionId) params.set('session_id', options.sessionId);
    if (lastEventId > 0) params.set('since_id', String(lastEventId));
    const query = params.toString();
    const url = query ? `${endpoint}?${query}` : endpoint;
    const headers: Record<string, string> = {
      Accept: 'text/event-stream',
      'Cache-Control': 'no-cache',
    };
    const token = options.getToken?.() ?? null;
    if (token) headers.Authorization = `Bearer ${token}`;
    if (lastEventId > 0) headers['Last-Event-ID'] = String(lastEventId);

    if (attempt === 0) setState('connecting');
    let connectionTimer: number | null = null;
    let connectedAt = 0;
    let receivedAny = false;
    try {
      connectionTimer = window.setTimeout(() => {
        controller?.abort();
      }, CONNECT_TIMEOUT_MS);
      const response = await fetchImpl(url, {
        method: 'GET',
        headers,
        signal,
        cache: 'no-store',
      });
      if (connectionTimer !== null) {
        window.clearTimeout(connectionTimer);
        connectionTimer = null;
      }
      if (closed) return;
      if (response.status === 401) {
        closed = true;
        setState('unauthorized');
        options.onUnauthorized?.();
        return;
      }
      if (!response.ok || !response.body) {
        throw new Error(`SSE 连接失败（HTTP ${response.status}）`);
      }
      connectedAt = Date.now();
      setState('connected');
      await consumeEventStream(response.body, (lines) => {
        receivedAny = true;
        attempt = 0;
        parseFrame(lines);
      });
      if (closed) return;
      // 服务重启 / 代理超时导致流正常结束：长时间连接过或收到过事件则从 1s 重新退避。
      if (!receivedAny && Date.now() - connectedAt >= 5000) attempt = 0;
      scheduleReconnect();
    } catch {
      if (closed) return;
      scheduleReconnect();
    } finally {
      if (connectionTimer !== null) window.clearTimeout(connectionTimer);
    }
  };

  void connect();

  return {
    close() {
      if (closed) return;
      closed = true;
      if (retryTimer !== null) {
        window.clearTimeout(retryTimer);
        retryTimer = null;
      }
      controller?.abort();
      controller = null;
    },
  };
}

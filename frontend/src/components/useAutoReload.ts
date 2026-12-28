// 视图自动刷新：订阅应用级 SSE 事件 + 断线兜底轮询 + 重连补同步。
import { useEffect, useRef } from 'react';
import type { EventStreamState } from '../types';
import { isDataRefreshEvent, useServerEvent } from './appBus';

interface AutoReloadOptions {
  /** SSE 已连接时的慢同步间隔（毫秒）；默认 30s。 */
  pollConnectedMs?: number;
  /** SSE 未连接时的兜底轮询间隔（毫秒）；默认 4s。 */
  pollOfflineMs?: number;
  /** 只响应类型判定为 true 的事件；默认使用 isDataRefreshEvent。 */
  filter?: (type: string) => boolean;
}

export function useAutoReload(eventState: EventStreamState, reload: () => void, options: AutoReloadOptions = {}): void {
  const reloadRef = useRef(reload);
  reloadRef.current = reload;
  const filterRef = useRef(options.filter);
  filterRef.current = options.filter;
  const timerRef = useRef<number | null>(null);

  useServerEvent((event) => {
    const accepted = filterRef.current ? filterRef.current(event.type) : isDataRefreshEvent(event.type);
    if (!accepted) return;
    if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null;
      reloadRef.current();
    }, 180);
  });

  const firstStateRef = useRef(true);
  useEffect(() => {
    if (firstStateRef.current) {
      firstStateRef.current = false;
      return;
    }
    reloadRef.current();
  }, [eventState]);

  const connectedMs = options.pollConnectedMs ?? 30000;
  const offlineMs = options.pollOfflineMs ?? 4000;
  useEffect(() => {
    const delay = eventState === 'connected' ? connectedMs : offlineMs;
    const timer = window.setInterval(() => reloadRef.current(), delay);
    return () => window.clearInterval(timer);
  }, [eventState, connectedMs, offlineMs]);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    };
  }, []);
}
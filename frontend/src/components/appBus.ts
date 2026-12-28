// 应用级 SSE 事件的本地广播：Workspace 把 /api/events 的每个事件转发到这里，
// 各视图/助理抽屉按需订阅，不必各自再建 SSE 连接。
import { useEffect, useRef } from 'react';
import type { ServerEvent } from '../types';

export type AppEventHandler = (event: ServerEvent) => void;

const handlers = new Set<AppEventHandler>();

export function emitServerEvent(event: ServerEvent): void {
  for (const handler of Array.from(handlers)) {
    try {
      handler(event);
    } catch {
      // 单个监听的异常不影响其它视图。
    }
  }
}

/** 视图内部发起的写操作完成后调用：让其它已挂载视图（以及当前视图）重新取数。 */
export function requestAppRefresh(): void {
  emitServerEvent({
    id: 0,
    type: 'ui_refresh',
    session_id: null,
    ts: Math.floor(Date.now() / 1000),
    data: {},
  });
}

/** 订阅应用事件；handler 通过 ref 保持最新，不会因重渲染反复注册。 */
export function useServerEvent(handler: AppEventHandler): void {
  const handlerRef = useRef(handler);
  handlerRef.current = handler;
  useEffect(() => {
    const listener: AppEventHandler = (event) => handlerRef.current(event);
    handlers.add(listener);
    return () => {
      handlers.delete(listener);
    };
  }, []);
}

/** 汇总常用刷新触发事件，判断某个 SSE/本地事件是否值得让页面重新取数。 */
export function isDataRefreshEvent(type: string): boolean {
  return (
    type === 'ui_refresh' ||
    type === 'reminder_due' ||
    type === 'task_changed' ||
    type === 'event_changed' ||
    type === 'memory_changed' ||
    type === 'change_set_created' ||
    type === 'change_set_resolved' ||
    type === 'inbox_suggestions_ready' ||
    type === 'briefing_ready' ||
    type === 'search_index_updated'
  );
}
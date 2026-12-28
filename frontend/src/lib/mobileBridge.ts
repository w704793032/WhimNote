// Android APK 的 JS 桥：原生层在 WebView 注入 window.WhimNative。
// 浏览器中不存在该对象，所有调用都安全跳过；仅当 WhimNote 以 Android 混合 App 运行时生效。
import { api } from '../api';

export interface WhimNativeBridge {
  platform?: () => string;
  appVersion?: () => string;
  ensurePermissions?: () => void;
  syncReminders?: (payload: string) => void;
  saveBase64File?: (filename: string, mime: string, base64: string) => string | null;
  toast?: (message: string) => void;
}

declare global {
  interface Window {
    WhimNative?: WhimNativeBridge;
  }
}

export function getWhimNative(): WhimNativeBridge | null {
  if (typeof window === 'undefined') return null;
  const native = window.WhimNative;
  return native && typeof native === 'object' ? native : null;
}

export function isNativeApp(): boolean {
  return getWhimNative() !== null;
}

export function ensureNativePermissions(): void {
  try {
    getWhimNative()?.ensurePermissions?.();
  } catch {
    // 权限请求失败不影响页面与其它原生能力。
  }
}

/**
 * 把服务端当前所有待触发提醒同步给 Android 原生层（AlarmManager 本地闹钟）。
 * 只安排下一次触发时间；重复提醒在服务端推进 next_fire_at 后，下次同步/前台事件再排下一轮。
 */
export async function syncNativeReminders(): Promise<boolean> {
  const native = getWhimNative();
  if (!native || typeof native.syncReminders !== 'function') return false;
  try {
    const response = await api.listReminders('scheduled');
    const now = Math.floor(Date.now() / 1000);
    const payload = (response?.reminders ?? [])
      .map((reminder) => {
        const next = Number(reminder.next_fire_at ?? reminder.remind_at ?? 0);
        if (!reminder.id || !Number.isFinite(next) || next <= now + 1) return null;
        return { id: reminder.id, text: reminder.text || '提醒', next: Math.floor(next) };
      })
      .filter((item): item is { id: string; text: string; next: number } => item !== null);
    native.syncReminders(JSON.stringify(payload));
    return true;
  } catch {
    // 未登录/网络不可用/页面正在跳登录时静默失败；下次可见或恢复时重试。
    return false;
  }
}

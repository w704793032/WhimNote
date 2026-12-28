// 仅 Android 混合 App 生效：把服务端提醒同步成本地闹钟，并在恢复/数据变化时重排。
import { useEffect } from 'react';
import { ensureNativePermissions, isNativeApp, syncNativeReminders } from '../lib/mobileBridge';
import { isDataRefreshEvent, useServerEvent } from './appBus';

export function MobileBridge() {
  useServerEvent((event) => {
    if (isNativeApp() && isDataRefreshEvent(event.type)) {
      window.dispatchEvent(new Event('whimnote-mobile-resync'));
    }
  });

  useEffect(() => {
    if (!isNativeApp()) return;
    let stopped = false;
    let busy = false;
    const run = (withPermissions = false) => {
      if (busy || stopped) return;
      busy = true;
      try {
        if (withPermissions) ensureNativePermissions();
        void syncNativeReminders().finally(() => { busy = false; });
      } catch {
        busy = false;
      }
    };
    const onResync = () => run(false);
    const onResume = () => run(false);
    const onVisibility = () => {
      if (document.visibilityState === 'visible') run(false);
    };
    window.addEventListener('whimnote-mobile-resync', onResync);
    window.addEventListener('whimnote-mobile-resume', onResume);
    window.addEventListener('focus', onResume);
    document.addEventListener('visibilitychange', onVisibility);
    run(true);
    const timer = window.setInterval(onVisibility, 60_000);
    return () => {
      stopped = true;
      window.clearInterval(timer);
      window.removeEventListener('whimnote-mobile-resync', onResync);
      window.removeEventListener('whimnote-mobile-resume', onResume);
      window.removeEventListener('focus', onResume);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, []);

  return null;
}

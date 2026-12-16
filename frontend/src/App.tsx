import { useCallback, useEffect, useRef, useState } from 'react';
import {
  api,
  ApiError,
  clearStoredToken,
  errorMessage,
  getStoredToken,
  persistToken,
  setAccessToken,
  setUnauthorizedHandler,
} from './api';
import type { AppConfig, NotifyFn } from './types';
import { LoginPage } from './components/LoginPage';
import { ToastStack, type ToastItem } from './components/ToastStack';
import { Icon } from './components/Icon';
import { Spinner } from './components/common';
import { Workspace } from './Workspace';

type Phase = 'boot' | 'login' | 'app';

function BootScreen() {
  return (
    <div className="login-page">
      <div className="login-glow" aria-hidden="true" />
      <div className="boot-card">
        <span className="brand-mark brand-mark-lg">
          <Icon name="sparkle" size={22} />
        </span>
        <h1 className="boot-title">WhimNote</h1>
        <div className="boot-loading">
          <Spinner size={18} />
          <span>正在连接本机服务…</span>
        </div>
      </div>
    </div>
  );
}

export default function App() {
  const [phase, setPhase] = useState<Phase>('boot');
  const [config, setConfig] = useState<AppConfig | null>(null);
  const [initialError, setInitialError] = useState<string | null>(null);
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const toastIdRef = useRef(0);

  const dismissToast = useCallback((id: number) => {
    setToasts((previous) => previous.filter((toast) => toast.id !== id));
  }, []);

  const notify = useCallback<NotifyFn>(
    (text, tone = 'info') => {
      toastIdRef.current += 1;
      const id = toastIdRef.current;
      setToasts((previous) => {
        if (previous.some((toast) => toast.text === text)) return previous;
        return [...previous.slice(-3), { id, text, tone }];
      });
      window.setTimeout(() => dismissToast(id), 4200);
    },
    [dismissToast],
  );

  // 启动校验：localStorage 中已有口令时，带 token 请求 /api/config 验证。
  useEffect(() => {
    const stored = getStoredToken();
    if (!stored) {
      setPhase('login');
      return;
    }
    setAccessToken(stored);
    let cancelled = false;
    void (async () => {
      try {
        const loaded = await api.getConfig();
        if (cancelled) return;
        setConfig(loaded);
        setPhase('app');
      } catch (bootFailure) {
        if (cancelled) return;
        if (bootFailure instanceof ApiError && bootFailure.status === 401) {
          clearStoredToken();
          setInitialError('口令已失效，请重新输入。');
        } else {
          setInitialError(errorMessage(bootFailure));
        }
        setPhase('login');
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // 主界面里任何请求 401：清 token 并回到口令页。
  useEffect(() => {
    if (phase !== 'app') {
      setUnauthorizedHandler(null);
      return;
    }
    setUnauthorizedHandler(() => {
      setConfig(null);
      setInitialError('登录已失效，请重新输入口令。');
      setPhase('login');
    });
    return () => setUnauthorizedHandler(null);
  }, [phase]);

  const handleLogin = useCallback(async (token: string) => {
    setAccessToken(token);
    try {
      const loaded = await api.getConfig();
      persistToken(token);
      setConfig(loaded);
      setInitialError(null);
      setPhase('app');
    } catch (loginFailure) {
      setAccessToken(null);
      throw loginFailure;
    }
  }, []);

  const handleLogout = useCallback(() => {
    clearStoredToken();
    setConfig(null);
    setInitialError(null);
    setToasts([]);
    setPhase('login');
  }, []);

  return (
    <>
      {phase === 'boot' ? (
        <BootScreen />
      ) : phase === 'login' || !config ? (
        <LoginPage initialError={initialError} onLogin={handleLogin} />
      ) : (
        <Workspace config={config} notify={notify} onLogout={handleLogout} />
      )}
      <ToastStack toasts={toasts} onDismiss={dismissToast} />
    </>
  );
}

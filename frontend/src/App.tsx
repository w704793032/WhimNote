import { useCallback, useEffect, useRef, useState } from 'react';
import { api, errorMessage } from './api';
import type { AppConfig, NotifyFn } from './types';
import { ToastStack, type ToastItem } from './components/ToastStack';
import { Icon } from './components/Icon';
import { Spinner } from './components/common';
import { Workspace } from './Workspace';

type Phase = 'boot' | 'error' | 'app';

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

function BootErrorScreen({ error, onRetry }: { error: string; onRetry: () => void }) {
  return (
    <div className="login-page">
      <div className="login-glow" aria-hidden="true" />
      <main className="login-card">
        <div className="login-brand">
          <span className="brand-mark brand-mark-lg">
            <Icon name="sparkle" size={21} />
          </span>
          <span className="login-wordmark">WhimNote</span>
        </div>
        <h1 className="login-title">暂时连不上本机服务</h1>
        <p className="login-desc">
          请确认 WhimNote 后端已启动（默认 127.0.0.1:8000），然后点下面的按钮重试。
        </p>
        <div className="form-error" role="alert">
          <Icon name="alert" size={14} />
          <span>{error}</span>
        </div>
        <button type="button" className="btn btn-primary" onClick={onRetry}>
          <Icon name="refresh" size={14} />
          重试
        </button>
      </main>
    </div>
  );
}

export default function App() {
  const [phase, setPhase] = useState<Phase>('boot');
  const [config, setConfig] = useState<AppConfig | null>(null);
  const [bootError, setBootError] = useState<string | null>(null);
  const [bootNonce, setBootNonce] = useState(0);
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

  // v0.5.1：访问口令已移除。启动时直接加载配置并进入工作台，不再有登录页或退出登录。
  useEffect(() => {
    let cancelled = false;
    setPhase('boot');
    setBootError(null);
    void (async () => {
      try {
        const loaded = await api.getConfig();
        if (cancelled) return;
        setConfig(loaded);
        setPhase('app');
      } catch (bootFailure) {
        if (cancelled) return;
        setBootError(errorMessage(bootFailure));
        setPhase('error');
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [bootNonce]);

  const retryBoot = useCallback(() => setBootNonce((value) => value + 1), []);

  return (
    <>
      {phase === 'boot' ? (
        <BootScreen />
      ) : phase === 'error' || !config ? (
        <BootErrorScreen error={bootError || '暂时无法连接后端服务。'} onRetry={retryBoot} />
      ) : (
        <Workspace config={config} notify={notify} />
      )}
      <ToastStack toasts={toasts} onDismiss={dismissToast} />
    </>
  );
}
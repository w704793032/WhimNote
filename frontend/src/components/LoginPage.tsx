import { useEffect, useState, type FormEvent } from 'react';
import { api, ApiError, errorMessage } from '../api';
import type { HealthInfo } from '../types';
import { Icon } from './Icon';
import { Spinner } from './common';

interface LoginPageProps {
  initialError: string | null;
  onLogin: (token: string) => Promise<void>;
}

export function LoginPage({ initialError, onLogin }: LoginPageProps) {
  const [value, setValue] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(initialError);
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [healthFailed, setHealthFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api
      .health()
      .then((info) => {
        if (!cancelled) setHealth(info);
      })
      .catch(() => {
        if (!cancelled) setHealthFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (initialError) setError(initialError);
  }, [initialError]);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) return;
    const token = value.trim();
    if (!token) {
      setError('请先输入访问口令。');
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      await onLogin(token);
    } catch (loginError) {
      setError(
        loginError instanceof ApiError && loginError.status === 401
          ? '口令不正确，请重新输入。'
          : errorMessage(loginError),
      );
    } finally {
      setSubmitting(false);
    }
  };

  const serverDown = healthFailed || (health !== null && !health.ok);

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
        <h1 className="login-title">随手记录，自动总结</h1>
        <p className="login-desc">
          本机单人使用的轻量记录服务。开始一个纪要会话，边记边生成临时总结；可手动总结、按间隔自动总结，
          并随时导出 HTML（可内嵌纪要插图）。
        </p>
        <div className="login-steps" aria-hidden="true">
          <span>随手记录</span>
          <Icon name="chevron" size={11} />
          <span>自动总结</span>
          <Icon name="chevron" size={11} />
          <span>导出纪要</span>
        </div>

        <form className="login-form" onSubmit={handleSubmit}>
          <label className="field-label" htmlFor="access-token">
            访问口令 APP_ACCESS_TOKEN
          </label>
          <div className="login-input-row">
            <input
              id="access-token"
              className="input login-input"
              type="password"
              autoComplete="off"
              autoFocus
              spellCheck={false}
              placeholder="输入 APP_ACCESS_TOKEN"
              value={value}
              disabled={submitting}
              onChange={(event) => setValue(event.target.value)}
            />
            <button
              type="submit"
              className="btn btn-primary login-submit"
              disabled={submitting || value.trim().length === 0}
            >
              {submitting ? (
                <>
                  <Spinner size={14} />
                  验证中…
                </>
              ) : (
                '进入'
              )}
            </button>
          </div>
          {error && (
            <div className="form-error" role="alert">
              <Icon name="alert" size={14} />
              <span>{error}</span>
            </div>
          )}
        </form>

        <div className="server-status">
          {serverDown ? (
            <>
              <span className="server-dot" data-state="down" aria-hidden="true" />
              <span>无法连接后端服务（127.0.0.1:8000），请先启动后端。</span>
            </>
          ) : health ? (
            <>
              <span className="server-dot" data-state="ok" aria-hidden="true" />
              <span>后端已就绪{health.version ? ` · v${health.version}` : ''}</span>
              {health.llm?.mock && <span className="server-tag">Mock 总结</span>}
            </>
          ) : (
            <>
              <Spinner size={12} />
              <span>正在检查后端服务…</span>
            </>
          )}
        </div>

        <footer className="login-footer">
          口令仅保存在当前浏览器 localStorage（键名 whimnote_token），退出登录即可清除。
        </footer>
      </main>
    </div>
  );
}

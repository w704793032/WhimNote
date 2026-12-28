// v0.6 视图共用的小型 UI 原语（无第三方依赖；类名统一 v06- 前缀）。
import type { ReactNode } from 'react';
import { Icon, type IconName } from './Icon';
import { Spinner } from './common';

export interface V06TabItem<K extends string> {
  key: K;
  label: string;
  count?: number | null;
  title?: string;
}

interface V06TabsProps<K extends string> {
  items: V06TabItem<K>[];
  active: K;
  onChange: (key: K) => void;
  ariaLabel?: string;
  className?: string;
}

export function V06Tabs<K extends string>({ items, active, onChange, ariaLabel, className }: V06TabsProps<K>) {
  return (
    <div
      className={className ? `v06-tabs ${className}` : 'v06-tabs'}
      role="tablist"
      aria-label={ariaLabel ?? '切换视图'}
    >
      {items.map((item) => (
        <button
          key={item.key}
          type="button"
          role="tab"
          aria-selected={item.key === active}
          title={item.title}
          className={item.key === active ? 'v06-tab is-active' : 'v06-tab'}
          onClick={() => onChange(item.key)}
        >
          {item.label}
          {typeof item.count === 'number' && item.count > 0 ? (
            <span className="v06-tab-count">{item.count}</span>
          ) : null}
        </button>
      ))}
    </div>
  );
}

interface V06PageHeadProps {
  title: string;
  subtitle?: ReactNode;
  actions?: ReactNode;
}

export function V06PageHead({ title, subtitle, actions }: V06PageHeadProps) {
  return (
    <div className="v06-page-head">
      <div className="v06-page-head-text">
        <h1 className="v06-page-title">{title}</h1>
        {subtitle ? <p className="v06-page-sub">{subtitle}</p> : null}
      </div>
      {actions ? <div className="v06-page-actions">{actions}</div> : null}
    </div>
  );
}

export function V06Loading({ label = '加载中…' }: { label?: string }) {
  return (
    <div className="v06-state" role="status" aria-live="polite">
      <Spinner size={18} />
      <span>{label}</span>
    </div>
  );
}

interface V06ErrorProps {
  message: string;
  onRetry?: () => void;
  title?: string;
}

export function V06Error({ message, onRetry, title = '加载失败' }: V06ErrorProps) {
  return (
    <div className="v06-state v06-error" role="alert">
      <span className="v06-state-icon is-danger">
        <Icon name="alert" size={20} />
      </span>
      <div className="v06-state-text">
        <strong>{title}</strong>
        <span>{message}</span>
      </div>
      {onRetry ? (
        <button type="button" className="btn btn-soft btn-sm" onClick={onRetry}>
          <Icon name="refresh" size={13} />
          重试
        </button>
      ) : null}
    </div>
  );
}

interface V06EmptyProps {
  icon?: IconName;
  title: string;
  description?: ReactNode;
  action?: ReactNode;
  compact?: boolean;
}

export function V06Empty({ icon = 'inbox', title, description, action, compact = false }: V06EmptyProps) {
  return (
    <div className={compact ? 'v06-empty is-compact' : 'v06-empty'}>
      <span className="v06-empty-icon">
        <Icon name={icon} size={20} />
      </span>
      <strong className="v06-empty-title">{title}</strong>
      {description ? <span className="v06-empty-desc">{description}</span> : null}
      {action ? <div className="v06-empty-action">{action}</div> : null}
    </div>
  );
}

type ChipTone = 'neutral' | 'accent' | 'ok' | 'warn' | 'danger' | 'info';

export function V06Chip({ label, tone = 'neutral', title }: { label: ReactNode; tone?: ChipTone; title?: string }) {
  return (
    <span className={`v06-chip is-${tone}`} title={title}>
      {label}
    </span>
  );
}

interface V06NoticeProps {
  tone?: 'info' | 'success' | 'warn' | 'error';
  children: ReactNode;
  onClose?: () => void;
  icon?: IconName;
}

export function V06Notice({ tone = 'info', children, onClose, icon }: V06NoticeProps) {
  const fallbackIcon: IconName = tone === 'error' || tone === 'warn' ? 'alert' : tone === 'success' ? 'check' : 'sparkle';
  return (
    <div className={`v06-notice is-${tone}`} role={tone === 'error' ? 'alert' : 'status'}>
      <Icon name={icon ?? fallbackIcon} size={15} />
      <div className="v06-notice-body">{children}</div>
      {onClose ? (
        <button type="button" className="icon-btn v06-notice-close" onClick={onClose} aria-label="关闭提示">
          <Icon name="close" size={13} />
        </button>
      ) : null}
    </div>
  );
}

export function V06KeyValue({ label, children }: { label: string; children: ReactNode }) {
  return (
    <span className="v06-kv">
      <span className="v06-kv-label">{label}</span>
      <span className="v06-kv-value">{children}</span>
    </span>
  );
}

/** 长原文默认截断，可展开查看全文（收件箱原文/建议使用）。 */
export function V06ClampText({ text, limit = 260, className }: { text: string; limit?: number; className?: string }) {
  const safe = typeof text === 'string' ? text : '';
  if (safe.length <= limit) return <span className={className}>{safe}</span>;
  return (
    <details className="v06-longtext">
      <summary>
        <span className={className}>{safe.slice(0, limit)}…</span>
        <span className="v06-longtext-toggle">展开全文</span>
      </summary>
      <span className={className}>{safe}</span>
    </details>
  );
}
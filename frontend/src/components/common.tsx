import { useEffect, type ReactNode } from 'react';
import type { BadgeTone } from '../types';
import { Icon, type IconName } from './Icon';

export function Spinner({ size = 16 }: { size?: number }) {
  return <span className="spinner" style={{ width: size, height: size }} aria-hidden="true" />;
}

interface StatusBadgeProps {
  label: string;
  tone: BadgeTone;
  dot?: boolean;
}

export function StatusBadge({ label, tone, dot = true }: StatusBadgeProps) {
  return (
    <span className={`badge badge-${tone}`}>
      {dot && <span className="badge-dot" aria-hidden="true" />}
      {label}
    </span>
  );
}

interface EmptyStateProps {
  icon?: IconName;
  title: string;
  description?: ReactNode;
  action?: ReactNode;
}

export function EmptyState({ icon = 'inbox', title, description, action }: EmptyStateProps) {
  return (
    <div className="empty-state">
      <span className="empty-icon">
        <Icon name={icon} size={22} />
      </span>
      <h3 className="empty-title">{title}</h3>
      {description && <div className="empty-desc">{description}</div>}
      {action && <div className="empty-action">{action}</div>}
    </div>
  );
}

interface ErrorStateProps {
  message: string;
  onRetry?: () => void;
  retryLabel?: string;
}

export function ErrorState({ message, onRetry, retryLabel = '重试' }: ErrorStateProps) {
  return (
    <div className="error-state" role="alert">
      <span className="error-icon">
        <Icon name="alert" size={20} />
      </span>
      <h3 className="error-title">出了点问题</h3>
      <p className="error-desc">{message}</p>
      {onRetry && (
        <button type="button" className="btn btn-soft btn-sm" onClick={onRetry}>
          <Icon name="refresh" size={14} />
          {retryLabel}
        </button>
      )}
    </div>
  );
}

interface ModalProps {
  title: string;
  description?: ReactNode;
  children?: ReactNode;
  footer?: ReactNode;
  onClose: () => void;
  closable?: boolean;
  size?: 'sm' | 'md' | 'lg';
}

export function Modal({ title, description, children, footer, onClose, closable = true, size = 'md' }: ModalProps) {
  useEffect(() => {
    if (!closable) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [closable, onClose]);

  return (
    <div
      className="modal-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && closable) onClose();
      }}
    >
      <div className={`modal modal-${size}`} role="dialog" aria-modal="true" aria-label={title}>
        <div className="modal-head">
          <h2 className="modal-title">{title}</h2>
          {closable && (
            <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭">
              <Icon name="close" size={16} />
            </button>
          )}
        </div>
        {description && <p className="modal-desc">{description}</p>}
        {children && <div className="modal-body">{children}</div>}
        {footer && <div className="modal-footer">{footer}</div>}
      </div>
    </div>
  );
}

export function TimelineSkeleton() {
  return (
    <div className="skeleton-list" aria-hidden="true">
      {Array.from({ length: 4 }, (_, index) => (
        <div className="skeleton-row" key={index}>
          <div className="skeleton skeleton-time" />
          <div className="skeleton skeleton-bubble" style={{ width: `${56 + index * 9}%` }} />
        </div>
      ))}
    </div>
  );
}

export function SummarySkeleton() {
  return (
    <div className="skeleton-list summary-skeleton" aria-hidden="true">
      <div className="skeleton skeleton-line" style={{ width: '44%' }} />
      <div className="skeleton skeleton-line" style={{ width: '100%' }} />
      <div className="skeleton skeleton-line" style={{ width: '92%' }} />
      <div className="skeleton skeleton-line" style={{ width: '68%' }} />
      <div className="skeleton skeleton-block" />
      <div className="skeleton skeleton-line" style={{ width: '86%' }} />
      <div className="skeleton skeleton-line" style={{ width: '74%' }} />
    </div>
  );
}

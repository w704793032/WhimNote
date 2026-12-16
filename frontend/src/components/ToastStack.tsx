import type { ToastTone } from '../types';
import { Icon, type IconName } from './Icon';

export interface ToastItem {
  id: number;
  text: string;
  tone: ToastTone;
}

const TONE_ICON: Record<ToastTone, IconName> = {
  info: 'clock',
  success: 'check',
  error: 'alert',
};

interface ToastStackProps {
  toasts: ToastItem[];
  onDismiss: (id: number) => void;
}

export function ToastStack({ toasts, onDismiss }: ToastStackProps) {
  if (toasts.length === 0) return null;
  return (
    <div className="toast-stack" role="status" aria-live="polite">
      {toasts.map((toast) => (
        <button
          type="button"
          key={toast.id}
          className="toast"
          data-tone={toast.tone}
          onClick={() => onDismiss(toast.id)}
        >
          <span className="toast-icon">
            <Icon name={TONE_ICON[toast.tone]} size={15} />
          </span>
          <span className="toast-text">{toast.text}</span>
          <span className="toast-close" aria-hidden="true">
            <Icon name="close" size={12} />
          </span>
        </button>
      ))}
    </div>
  );
}

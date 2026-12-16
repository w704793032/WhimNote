import type { Session } from '../types';
import { sessionStatusMeta } from '../lib/format';
import { Icon } from './Icon';
import { StatusBadge } from './common';

interface TopBarProps {
  /** 当前正在查看的会话（可能为已归档会话）。 */
  session: Session | null;
  /** 当前进行中的会话；存在时右上角显示「新建纪要」。 */
  activeSession: Session | null;
  historyCount: number;
  onStart: () => void;
  onCreate: () => void;
  onOpenHistory: () => void;
  onOpenSettings: () => void;
  onLogout: () => void;
}

export function TopBar({
  session,
  activeSession,
  historyCount,
  onStart,
  onCreate,
  onOpenHistory,
  onOpenSettings,
  onLogout,
}: TopBarProps) {
  const status = sessionStatusMeta(session?.status);
  const hasActive = activeSession !== null;
  const activeTitle = activeSession?.title?.trim() || '未命名纪要';

  return (
    <header className="topbar">
      <div className="topbar-brand">
        <span className="brand-mark">
          <Icon name="sparkle" size={18} />
        </span>
        <div className="brand-text">
          <span className="brand-name">WhimNote</span>
          <span className="brand-tag">随手记录 · 自动总结</span>
        </div>
      </div>

      <div className="topbar-session">
        {session ? (
          <>
            <StatusBadge label={status.label} tone={status.tone} />
            <span className="topbar-title">{session.title || '未命名纪要'}</span>
          </>
        ) : (
          <span className="topbar-title topbar-title-idle">随手记录</span>
        )}
      </div>

      <div className="topbar-actions">
        {hasActive ? (
          <button
            type="button"
            className="btn btn-primary"
            onClick={onCreate}
            title={`新建纪要；当前「${activeTitle}」将归档`}
          >
            <Icon name="plus" size={15} />
            新建纪要
          </button>
        ) : (
          <button
            type="button"
            className="btn btn-primary"
            onClick={onStart}
            title="开始一个新的纪要会话"
          >
            <Icon name="plus" size={15} />
            开始记录
          </button>
        )}

        <span className="topbar-divider" aria-hidden="true" />

        <button
          type="button"
          className="icon-btn topbar-settings"
          onClick={onOpenSettings}
          aria-label="大模型设置"
          title="大模型设置"
        >
          <Icon name="settings" size={17} />
        </button>
        <button type="button" className="btn btn-ghost" onClick={onOpenHistory}>
          <Icon name="history" size={15} />
          历史会话
          {historyCount > 0 && <span className="count-pill">{historyCount}</span>}
        </button>
        <button type="button" className="btn btn-ghost" onClick={onLogout}>
          <Icon name="logout" size={15} />
          退出
        </button>
      </div>
    </header>
  );
}

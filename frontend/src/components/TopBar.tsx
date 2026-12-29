import type { MainView, Session } from '../types';
import { sessionStatusMeta } from '../lib/format';
import { Icon, type IconName } from './Icon';
import { StatusBadge } from './common';

const NAV_ITEMS: { key: MainView; label: string; icon: IconName }[] = [
  { key: 'today', label: '今日', icon: 'clock' },
  { key: 'arrangement', label: '安排', icon: 'calendar' },
  { key: 'trip', label: '行程', icon: 'map' },
  { key: 'records', label: '记录', icon: 'inbox' },
  { key: 'recall', label: '回忆', icon: 'search' },
];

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
  /** v0.6：当前主入口（默认 records 兼容旧调用）。 */
  view?: MainView;
  onNavigate?: (view: MainView) => void;
  onOpenAssistant?: () => void;
  /** 非记录页的主按钮：回到今日并聚焦随手记输入。 */
  onQuickCapture?: () => void;
  /** 收件箱待处理数量（显示在「记录」入口的小角标）。 */
  inboxCount?: number;
}

export function TopBar({
  session,
  activeSession,
  historyCount,
  onStart,
  onCreate,
  onOpenHistory,
  onOpenSettings,
  view = 'records',
  onNavigate,
  onOpenAssistant,
  onQuickCapture,
  inboxCount = 0,
}: TopBarProps) {
  const status = sessionStatusMeta(session?.status);
  const hasActive = activeSession !== null;
  const activeTitle = activeSession?.title?.trim() || '未命名纪要';

  return (
    <header className={view === 'records' ? 'topbar v06-topbar is-records-view' : 'topbar v06-topbar'}>
      <div className="topbar-brand">
        <span className="brand-mark">
          <Icon name="sparkle" size={18} />
        </span>
        <div className="brand-text">
          <span className="brand-name">WhimNote</span>
          <span className="brand-tag">随手记录 · 自动总结 · 个人助理</span>
        </div>
      </div>

      <nav className="v06-nav" aria-label="主导航">
        {NAV_ITEMS.map((item) => {
          const active = view === item.key;
          return (
            <button
              key={item.key}
              type="button"
              className={active ? 'v06-nav-item is-active' : 'v06-nav-item'}
              aria-current={active ? 'page' : undefined}
              onClick={() => onNavigate?.(item.key)}
            >
              <Icon name={item.icon} size={15} />
              <span>{item.label}</span>
              {item.key === 'records' && inboxCount > 0 ? (
                <span className="v06-nav-badge" title={`收件箱 ${inboxCount} 条待处理`}>
                  {inboxCount > 99 ? '99+' : inboxCount}
                </span>
              ) : null}
            </button>
          );
        })}
      </nav>

      {view === 'records' ? (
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
      ) : null}

      <div className="topbar-actions">
        {view === 'records' ? (
          <>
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

            <button type="button" className="btn btn-ghost v06-history-btn" onClick={onOpenHistory}>
              <Icon name="history" size={15} />
              <span className="v06-btn-label">历史会话</span>
              {historyCount > 0 && <span className="count-pill">{historyCount}</span>}
            </button>
          </>
        ) : onQuickCapture ? (
          <button
            type="button"
            className="btn btn-primary v06-quick-btn"
            onClick={onQuickCapture}
            title="回到今日，马上记一句话或交给助理（不用先进纪要）"
          >
            <Icon name="plus" size={15} />
            记一笔
          </button>
        ) : null}

        <span className="topbar-divider" aria-hidden="true" />

        <button
          type="button"
          className="btn btn-soft v06-assistant-btn"
          onClick={onOpenAssistant}
          title="打开全局助理（Ctrl+K）"
          aria-label="打开全局助理"
        >
          <Icon name="sparkle" size={15} />
          助理
          <kbd className="v06-kbd v06-assistant-kbd">Ctrl K</kbd>
        </button>

        <button
          type="button"
          className="icon-btn topbar-settings"
          onClick={onOpenSettings}
          aria-label="大模型设置"
          title="大模型设置与诊断（模型 / 能力 / 诊断）"
        >
          <Icon name="settings" size={17} />
        </button>
      </div>
    </header>
  );
}
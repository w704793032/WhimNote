// 版本历史：查看每版请求/回复摘要，恢复旧版（后端会保存为新版本，不覆盖历史）。
import { markdownPreview } from './MarkdownText';
import { TripIcon } from './TripIcons';
import { formatDateTime, textOf } from './trip-utils';
import type { TripVersion } from './trip-types';

interface TripVersionHistoryProps {
  versions: TripVersion[];
  currentVersion: number;
  restoringVersion: number | null;
  disabled?: boolean;
  onRestore: (version: number) => void;
}

export function TripVersionHistory({
  versions,
  currentVersion,
  restoringVersion,
  disabled = false,
  onRestore,
}: TripVersionHistoryProps) {
  const sorted = [...versions].sort((a, b) => b.version - a.version);
  return (
    <section className="trip-versions" aria-label="版本历史">
      <div className="trip-versions-head">
        <div>
          <span className="trip-eyebrow">VERSIONS</span>
          <h3 className="trip-section-title trip-section-title-sm">
            <TripIcon name="history" size={16} />
            版本历史
            <span className="trip-count">{sorted.length}</span>
          </h3>
        </div>
        <span className="trip-hint">每次调整都会追加新版本；恢复旧版会复制为新版本，不覆盖历史。</span>
      </div>
      {sorted.length === 0 ? (
        <p className="trip-versions-empty">
          {currentVersion > 0
            ? '已生成当前版本 v' + currentVersion + '，版本列表刷新后出现。'
            : '还没有版本记录，规划完成后会出现在这里。'}
        </p>
      ) : (
        <ol className="trip-version-list">
          {sorted.map((version) => {
            const isCurrent = version.version === currentVersion;
            const message = textOf(version.message);
            const reply = textOf(version.reply_md);
            const busy = restoringVersion === version.version;
            return (
              <li className={isCurrent ? 'trip-version is-current' : 'trip-version'} key={version.version}>
                <div className="trip-version-top">
                  <span className="trip-version-no">v{version.version}</span>
                  {isCurrent && (
                    <span className="trip-pill trip-pill-ok">
                      <TripIcon name="check" size={11} />
                      当前
                    </span>
                  )}
                  <span className="trip-version-time">
                    <TripIcon name="clock" size={12} />
                    {formatDateTime(version.created_at)}
                  </span>
                  {!isCurrent && (
                    <button
                      type="button"
                      className="trip-btn trip-btn-ghost trip-btn-xs trip-version-restore"
                      onClick={() => onRestore(version.version)}
                      disabled={disabled || busy}
                      title={'把 v' + version.version + ' 的内容恢复为新版本'}
                    >
                      {busy ? (
                        <span className="trip-spinner trip-spinner-xs" aria-hidden="true" />
                      ) : (
                        <TripIcon name="undo" size={13} />
                      )}
                      {busy ? '正在恢复…' : '恢复此版本'}
                    </button>
                  )}
                </div>
                {message && <p className="trip-version-msg">「{message}」</p>}
                {reply && (
                  <p className="trip-version-reply" title={reply}>
                    {markdownPreview(reply, 220)}
                  </p>
                )}
                {!message && !reply && <p className="trip-version-reply">（该版本没有文字说明）</p>}
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}

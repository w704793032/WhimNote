import { Icon } from './Icon';

/** 只接受 http/https 链接，避免把来源数据里的非预期协议放进 href。 */
export function safeHttpUrl(raw?: string | null): string | null {
  const value = typeof raw === 'string' ? raw.trim() : '';
  if (!value) return null;
  try {
    const parsed = new URL(value);
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') return parsed.href;
  } catch {
    // 非法 URL 当作没有来源链接。
  }
  return null;
}

function displayHost(href: string): string {
  try {
    return new URL(href).host.replace(/^www\./i, '');
  } catch {
    return href;
  }
}

interface SourceLinkCardProps {
  url?: string | null;
  title?: string | null;
  compact?: boolean;
}

/** 链接剪藏来源卡：外链新窗口打开，带 noopener/noreferrer。 */
export function SourceLinkCard({ url, title, compact = false }: SourceLinkCardProps) {
  const href = safeHttpUrl(url);
  if (!href) return null;
  const cleanTitle = (title ?? '').trim();
  const displayTitle = cleanTitle || displayHost(href);
  return (
    <a
      className={`source-link-card${compact ? ' is-compact' : ''}`}
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      title={cleanTitle ? `${cleanTitle}\n${href}` : href}
    >
      <span className="source-link-icon" aria-hidden="true">
        <Icon name="link" size={13} />
      </span>
      <span className="source-link-body">
        <span className="source-link-title">{displayTitle}</span>
        <span className="source-link-url">{displayHost(href)}</span>
      </span>
      <Icon name="chevron" size={12} className="source-link-arrow" />
    </a>
  );
}

// 轻量 Markdown 渲染：标题 / 列表 / 引用 / 代码块 / 粗斜体 / 行内代码 / 链接。
// 只生成 React 文本节点，不使用 dangerouslySetInnerHTML；链接仅允许 http(s)。
import { Fragment, type ReactNode } from 'react';

const INLINE_PATTERN =
  /(\*\*[^*\n]+\*\*|`[^`\n]+`|\[[^\]\n]+\]\(https?:\/\/[^\s)]+\)|https?:\/\/[^\s<>()]+|\*[^*\n]+\*)/g;

function inlineMarkdown(value: string): ReactNode[] {
  const parts = value.split(INLINE_PATTERN).filter((part) => part !== undefined && part !== '');
  return parts.map((part, index) => {
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
      return <strong key={index}>{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) {
      return <code key={index}>{part.slice(1, -1)}</code>;
    }
    if (part.startsWith('*') && part.endsWith('*') && part.length > 2) {
      return <em key={index}>{part.slice(1, -1)}</em>;
    }
    const link = /^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)$/.exec(part);
    if (link) {
      return (
        <a key={index} href={link[2]} target="_blank" rel="noopener noreferrer">
          {link[1]}
        </a>
      );
    }
    if (/^https?:\/\//.test(part)) {
      const bare = /^(https?:\/\/[^\s<>()]+?)([.,;:!?，。；：！？）】]*)$/.exec(part);
      if (bare) {
        return (
          <Fragment key={index}>
            <a href={bare[1]} target="_blank" rel="noopener noreferrer">
              {bare[1]}
            </a>
            {bare[2]}
          </Fragment>
        );
      }
      return (
        <a key={index} href={part} target="_blank" rel="noopener noreferrer">
          {part}
        </a>
      );
    }
    return <Fragment key={index}>{part}</Fragment>;
  });
}

function isBlockStart(line: string): boolean {
  const trimmed = line.trim();
  return (
    trimmed === '' ||
    trimmed.startsWith('```') ||
    /^#{1,4}\s+/.test(trimmed) ||
    /^[-*•]\s+/.test(trimmed) ||
    /^\d+[.)]\s+/.test(trimmed) ||
    /^>\s?/.test(trimmed)
  );
}

export function MarkdownText({ text, className }: { text: string; className?: string }) {
  const lines = (text || '').replace(/\r\n?/g, '\n').split('\n');
  const blocks: ReactNode[] = [];
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    const trimmed = line.trim();
    if (!trimmed) {
      index += 1;
      continue;
    }
    if (trimmed.startsWith('```')) {
      const code: string[] = [];
      index += 1;
      while (index < lines.length && !lines[index].trim().startsWith('```')) {
        code.push(lines[index]);
        index += 1;
      }
      if (index < lines.length) index += 1;
      blocks.push(
        <pre className="trip-md-pre" key={'pre-' + index}>
          <code>{code.join('\n')}</code>
        </pre>,
      );
      continue;
    }
    const heading = /^(#{1,4})\s+(.+)$/.exec(trimmed);
    if (heading) {
      const Tag = ('h' + heading[1].length) as 'h1' | 'h2' | 'h3' | 'h4';
      blocks.push(<Tag key={'h-' + index}>{inlineMarkdown(heading[2])}</Tag>);
      index += 1;
      continue;
    }
    if (/^>\s?/.test(trimmed)) {
      const quote: string[] = [];
      while (index < lines.length && /^>\s?/.test(lines[index].trim())) {
        quote.push(lines[index].trim().replace(/^>\s?/, ''));
        index += 1;
      }
      blocks.push(<blockquote key={'quote-' + index}>{inlineMarkdown(quote.join(' '))}</blockquote>);
      continue;
    }
    if (/^[-*•]\s+/.test(trimmed)) {
      const items: ReactNode[] = [];
      while (index < lines.length && /^[-*•]\s+/.test(lines[index].trim())) {
        items.push(<li key={'li-' + index}>{inlineMarkdown(lines[index].trim().replace(/^[-*•]\s+/, ''))}</li>);
        index += 1;
      }
      blocks.push(<ul key={'ul-' + index}>{items}</ul>);
      continue;
    }
    if (/^\d+[.)]\s+/.test(trimmed)) {
      const items: ReactNode[] = [];
      while (index < lines.length && /^\d+[.)]\s+/.test(lines[index].trim())) {
        items.push(<li key={'oli-' + index}>{inlineMarkdown(lines[index].trim().replace(/^\d+[.)]\s+/, ''))}</li>);
        index += 1;
      }
      blocks.push(<ol key={'ol-' + index}>{items}</ol>);
      continue;
    }
    const paragraph: string[] = [line];
    index += 1;
    while (index < lines.length && !isBlockStart(lines[index])) {
      paragraph.push(lines[index]);
      index += 1;
    }
    blocks.push(
      <p key={'p-' + index}>
        {paragraph.map((part, partIndex) => (
          <Fragment key={partIndex}>
            {partIndex > 0 && <br />}
            {inlineMarkdown(part)}
          </Fragment>
        ))}
      </p>,
    );
  }
  return <div className={className ? 'trip-md ' + className : 'trip-md'}>{blocks}</div>;
}

/** 取 Markdown 的纯文本预览（用于版本记录等短摘要）。 */
export function markdownPreview(text: string, maxLength = 160): string {
  const plain = (text || '')
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/^#{1,4}\s+/gm, '')
    .replace(/^>\s?/gm, '')
    .replace(/^[-*•]\s+/gm, '')
    .replace(/^\d+[.)]\s+/gm, '')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/\*([^*]+)\*/g, '$1')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/\s+/g, ' ')
    .trim();
  if (plain.length <= maxLength) return plain;
  return plain.slice(0, maxLength).trimEnd() + '…';
}

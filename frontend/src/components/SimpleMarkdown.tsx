// 轻量 Markdown 渲染（纯 React 节点，不使用 dangerouslySetInnerHTML）：助理回复、简报、回忆回答共用。
// 支持：标题、段落、无序/有序列表、引用、代码块、分隔线、**加粗**、`行内代码`、http(s) 链接。
import { Fragment, type ReactNode } from 'react';

function safeHttpUrl(raw: string): string | null {
  const value = raw.trim();
  return /^https?:\/\//i.test(value) ? value : null;
}

function renderInline(text: string, keyPrefix: string): ReactNode[] {
  const pattern = /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|\*\*([^*]+)\*\*|`([^`]+)`/g;
  const nodes: ReactNode[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let index = 0;
  while ((match = pattern.exec(text)) !== null) {
    if (match.index > lastIndex) nodes.push(text.slice(lastIndex, match.index));
    const tokenKey = `${keyPrefix}-i${index++}`;
    if (match[1] !== undefined && match[2] !== undefined) {
      const href = safeHttpUrl(match[2]);
      if (href) {
        nodes.push(
          <a key={tokenKey} href={href} target="_blank" rel="noopener noreferrer" className="v06-md-link">
            {match[1]}
          </a>,
        );
      } else {
        nodes.push(match[0]);
      }
    } else if (match[3] !== undefined) {
      nodes.push(<strong key={tokenKey}>{match[3]}</strong>);
    } else if (match[4] !== undefined) {
      nodes.push(<code key={tokenKey} className="v06-md-inline-code">{match[4]}</code>);
    }
    lastIndex = pattern.lastIndex;
  }
  if (lastIndex < text.length) nodes.push(text.slice(lastIndex));
  return nodes;
}

function isBlockStart(line: string): boolean {
  const trimmed = line.trim();
  return (
    trimmed.startsWith('```') ||
    /^#{1,6}\s+/.test(trimmed) ||
    /^[-*+]\s+/.test(trimmed) ||
    /^\d+[.)]\s+/.test(trimmed) ||
    trimmed.startsWith('>') ||
    /^-{3,}$/.test(trimmed) ||
    /^\*{3,}$/.test(trimmed) ||
    /^_{3,}$/.test(trimmed)
  );
}

function renderBlocks(text: string): ReactNode[] {
  const lines = text.replace(/\r\n?/g, '\n').split('\n');
  const blocks: ReactNode[] = [];
  let cursor = 0;
  let blockIndex = 0;
  while (cursor < lines.length) {
    const line = lines[cursor];
    const trimmed = line.trim();
    if (!trimmed) {
      cursor += 1;
      continue;
    }
    const key = `b${blockIndex++}`;
    if (trimmed.startsWith('```')) {
      const language = trimmed.slice(3).trim();
      const codeLines: string[] = [];
      cursor += 1;
      while (cursor < lines.length && !lines[cursor].trim().startsWith('```')) {
        codeLines.push(lines[cursor]);
        cursor += 1;
      }
      if (cursor < lines.length) cursor += 1;
      blocks.push(
        <pre key={key} className="v06-md-code" data-language={language || undefined}>
          <code>{codeLines.join('\n')}</code>
        </pre>,
      );
      continue;
    }
    const heading = /^(#{1,6})\s+(.*)$/.exec(trimmed);
    if (heading) {
      const level = Math.min(heading[1].length, 4);
      const content = renderInline(heading[2].replace(/\s+#+\s*$/, ''), key);
      if (level <= 2) blocks.push(<h4 key={key} className="v06-md-h">{content}</h4>);
      else if (level === 3) blocks.push(<h5 key={key} className="v06-md-h">{content}</h5>);
      else blocks.push(<h6 key={key} className="v06-md-h">{content}</h6>);
      cursor += 1;
      continue;
    }
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      blocks.push(<hr key={key} className="v06-md-hr" />);
      cursor += 1;
      continue;
    }
    if (trimmed.startsWith('>')) {
      const quoteLines: string[] = [];
      while (cursor < lines.length && lines[cursor].trim().startsWith('>')) {
        quoteLines.push(lines[cursor].trim().replace(/^>\s?/, ''));
        cursor += 1;
      }
      blocks.push(
        <blockquote key={key} className="v06-md-quote">
          {renderInline(quoteLines.join(' '), key)}
        </blockquote>,
      );
      continue;
    }
    if (/^[-*+]\s+/.test(trimmed) || /^\d+[.)]\s+/.test(trimmed)) {
      const ordered = /^\d+[.)]\s+/.test(trimmed);
      const items: string[] = [];
      while (cursor < lines.length) {
        const current = lines[cursor].trim();
        const matches = ordered ? /^\d+[.)]\s+(.*)$/.exec(current) : /^[-*+]\s+(.*)$/.exec(current);
        if (!matches) break;
        items.push(matches[1]);
        cursor += 1;
      }
      const listItems = items.map((item, itemIndex) => (
        <li key={`${key}-li${itemIndex}`}>
          {item.startsWith('[ ] ') || item.startsWith('[x] ') || item.startsWith('[X] ') ? (
            <span className="v06-md-check">{item.slice(0, 3).toLowerCase() === '[x]' ? '☑' : '☐'} </span>
          ) : null}
          {renderInline(
            /^\[[ xX]\]\s+/.test(item) ? item.replace(/^\[[ xX]\]\s+/, '') : item,
            `${key}-li${itemIndex}`,
          )}
        </li>
      ));
      blocks.push(
        ordered ? (
          <ol key={key} className="v06-md-list">{listItems}</ol>
        ) : (
          <ul key={key} className="v06-md-list">{listItems}</ul>
        ),
      );
      continue;
    }
    const paragraphLines: string[] = [line];
    cursor += 1;
    while (cursor < lines.length && lines[cursor].trim() && !isBlockStart(lines[cursor])) {
      paragraphLines.push(lines[cursor]);
      cursor += 1;
    }
    blocks.push(
      <p key={key} className="v06-md-p">
        {paragraphLines.map((part, partIndex) => (
          <Fragment key={`${key}-p${partIndex}`}>
            {partIndex > 0 ? <br /> : null}
            {renderInline(part, `${key}-p${partIndex}`)}
          </Fragment>
        ))}
      </p>,
    );
  }
  return blocks;
}

export function SimpleMarkdown({ text, className }: { text?: string | null; className?: string }) {
  const source = typeof text === 'string' ? text : '';
  if (!source.trim()) return null;
  const classes = className ? `v06-md ${className}` : 'v06-md';
  return <div className={classes}>{renderBlocks(source)}</div>;
}
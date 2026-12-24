import { Fragment, type ReactNode } from 'react';

interface SafeMarkdownProps {
  text: string;
}

/**
 * Render inline Markdown (**bold**, *italic*, `code`) into plain React nodes.
 * Zero raw HTML parsing and zero dangerouslySetInnerHTML.
 */
function renderInline(line: string, keyPrefix: string): ReactNode[] {
  const tokens: ReactNode[] = [];
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*\n]+\*)/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let partIdx = 0;

  while ((match = pattern.exec(line)) !== null) {
    if (match.index > lastIndex) {
      tokens.push(line.slice(lastIndex, match.index));
    }
    const token = match[0];
    const key = `${keyPrefix}-${partIdx++}`;
    if (token.startsWith('**') && token.endsWith('**')) {
      tokens.push(<strong key={key}>{token.slice(2, -2)}</strong>);
    } else if (token.startsWith('`') && token.endsWith('`')) {
      tokens.push(
        <code key={key} className="md-code">
          {token.slice(1, -1)}
        </code>,
      );
    } else if (token.startsWith('*') && token.endsWith('*')) {
      tokens.push(<em key={key}>{token.slice(1, -1)}</em>);
    } else {
      tokens.push(token);
    }
    lastIndex = pattern.lastIndex;
  }

  if (lastIndex < line.length) {
    tokens.push(line.slice(lastIndex));
  }
  return tokens;
}

/**
 * Safe, lightweight React Markdown renderer for assistant messages.
 * Supports headings (#..###), bullet lists (- / *), numbered lists, paragraphs,
 * bold (**text**), italic (*text*), and inline code (`D0001`).
 */
export function SafeMarkdown({ text }: SafeMarkdownProps) {
  const lines = text.replace(/\r\n/g, '\n').split('\n');
  const blocks: ReactNode[] = [];
  let listItems: Array<{ content: string; ordered: boolean; indent: number }> = [];
  let paragraphLines: string[] = [];
  let blockKey = 0;

  const flushParagraph = () => {
    if (paragraphLines.length === 0) return;
    const key = `p-${blockKey++}`;
    blocks.push(
      <p key={key} className="md-p">
        {paragraphLines.map((ln, idx) => (
          <Fragment key={`${key}-ln-${idx}`}>
            {idx > 0 && <br />}
            {renderInline(ln, `${key}-${idx}`)}
          </Fragment>
        ))}
      </p>,
    );
    paragraphLines = [];
  };

  const flushList = () => {
    if (listItems.length === 0) return;
    const key = `list-${blockKey++}`;
    const isOrdered = listItems[0].ordered;
    const items = listItems.map((item, idx) => (
      <li
        key={`${key}-li-${idx}`}
        className={item.indent > 0 ? 'md-li-nested' : 'md-li'}
      >
        {renderInline(item.content, `${key}-${idx}`)}
      </li>
    ));
    blocks.push(
      isOrdered ? (
        <ol key={key} className="md-list">
          {items}
        </ol>
      ) : (
        <ul key={key} className="md-list">
          {items}
        </ul>
      ),
    );
    listItems = [];
  };

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (!trimmed) {
      flushParagraph();
      flushList();
      continue;
    }

    const headingMatch = /^(#{1,3})\s+(.+)$/.exec(trimmed);
    if (headingMatch) {
      flushParagraph();
      flushList();
      const level = headingMatch[1].length;
      const content = headingMatch[2];
      const key = `h-${blockKey++}`;
      const cls = level === 1 ? 'md-h1' : level === 2 ? 'md-h2' : 'md-h3';
      blocks.push(
        <div key={key} role="heading" aria-level={level + 1} className={cls}>
          {renderInline(content, key)}
        </div>,
      );
      continue;
    }

    const ulMatch = /^(\s*)[-*]\s+(.+)$/.exec(rawLine);
    if (ulMatch) {
      flushParagraph();
      if (listItems.length > 0 && listItems[0].ordered) {
        flushList();
      }
      listItems.push({ content: ulMatch[2], ordered: false, indent: ulMatch[1].length });
      continue;
    }

    const olMatch = /^(\s*)\d+[.)]\s+(.+)$/.exec(rawLine);
    if (olMatch) {
      flushParagraph();
      if (listItems.length > 0 && !listItems[0].ordered) {
        flushList();
      }
      listItems.push({ content: olMatch[2], ordered: true, indent: olMatch[1].length });
      continue;
    }

    flushList();
    paragraphLines.push(trimmed);
  }

  flushParagraph();
  flushList();

  return <div className="md-root">{blocks}</div>;
}

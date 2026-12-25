import { type CSSProperties, useMemo } from 'react';

import { mdToHtml } from '../../utils/markdown';

interface MarkdownHtmlProps {
  markdown: string | null | undefined;
  className?: string;
  style?: CSSProperties;
}

/** Renders sanitized markdown. */
export function MarkdownHtml({ markdown, className, style }: MarkdownHtmlProps) {
  const html = useMemo(() => (markdown ? mdToHtml(markdown) : ''), [markdown]);
  return <div className={className} style={style} dangerouslySetInnerHTML={{ __html: html }} />;
}

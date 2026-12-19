import { type CSSProperties, useMemo } from 'react';

import { mdToHtml } from '../../utils/markdown';

interface MarkdownHtmlProps {
  markdown: string | null | undefined;
  className?: string;
  style?: CSSProperties;
}

/** Renders sanitized markdown (see `useMarkdownHtml`); the conversion is memoized on the text. */
export function MarkdownHtml({ markdown, className, style }: MarkdownHtmlProps) {
  const html = useMarkdownHtml(markdown);
  return <div className={className} style={style} dangerouslySetInnerHTML={{ __html: html }} />;
}

function useMarkdownHtml(markdown: string | null | undefined): string {
  return useMemo(() => (markdown ? mdToHtml(markdown) : ''), [markdown]);
}

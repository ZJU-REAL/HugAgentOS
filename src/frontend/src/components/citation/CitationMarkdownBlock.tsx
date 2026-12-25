import { memo, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useSyntaxHighlighting } from '../../utils/syntaxHighlighting';
import CitationHtmlBlock, { type CitationMarker } from './CitationHtmlBlock';
import { mdToHtml, settledMdToHtml, ensureKatexLoaded, hasLatex, hasMermaid } from '../../utils/markdown';
import { MermaidBlock, extractMermaidCharts } from '../chat/MermaidBlock';
import type { CitationItem } from '../../types';
import { citationMarkerParts, citationMarkerRe } from '../../utils/citations';
import '../../styles/chat/grapheme-reveal.css';

const STREAMING_TAIL_RE = /\[\[\s*e?\d*\]?$|\[[^[\]\n]{0,120}(?:\](?:\([^()\n]{0,300})?)?$/;
const BADGE_LABELS = new Set(['', '#', '来源', '出处', '参考', '引用', '详见', '来源链接', 'source', 'sources', 'ref', 'link']);
const EMPTY_MERMAID: Array<{ element: HTMLElement; chart: string }> = [];

function markerParts(m: RegExpExecArray | RegExpMatchArray): { id: string; label: string } {
  const { id, label } = citationMarkerParts(m);
  return { id, label: BADGE_LABELS.has(label.toLowerCase()) ? '' : label };
}
const escapeText = (text: string) => text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const sameCitations = (a: CitationItem[], b: CitationItem[]) => a === b || (a.length === b.length && a.every((x, i) => {
  const y = b[i];
  return x.id === y.id && x.title === y.title && x.snippet === y.snippet && x.url === y.url
    && x.source_type === y.source_type && x.tool_id === y.tool_id && x.tool_name === y.tool_name;
}));

const CitationMarkdownBlock = memo(function CitationMarkdownBlock({
  text, isMarkdown, citations, messageIsStreaming, streamingSnapshot, onCitationAction, className,
}: {
  text: string; isMarkdown: boolean; citations: CitationItem[]; messageIsStreaming?: boolean;
  streamingSnapshot?: number; onCitationAction?: (citation: CitationItem) => void; className?: string;
}) {
  const highlightRevision = useSyntaxHighlighting();
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [mermaidCharts, setMermaidCharts] = useState(EMPTY_MERMAID);
  const [latexReady, setLatexReady] = useState(false);

  const normalizedText = useMemo(() => {
    const stripped = messageIsStreaming ? text.replace(STREAMING_TAIL_RE, '') : text;
    return stripped.replace(citationMarkerRe(), (match, ...groups) => {
      const { id, label } = markerParts([match, groups[0], groups[1], groups[2], groups[3]] as unknown as RegExpMatchArray);
      return citations.some((c) => c.id === id) ? match : label;
    });
  }, [text, messageIsStreaming, citations]);

  const hasFencedCode = useMemo(() => /```|~~~/.test(normalizedText), [normalizedText]);
  const codeRevision = isMarkdown && hasFencedCode ? highlightRevision : 0;
  const hasCit = useMemo(() => citations.length > 0 && citationMarkerRe().test(normalizedText), [citations, normalizedText]);

  const { html: renderedHtml, markers } = useMemo(() => {
    const toHtml = messageIsStreaming ? mdToHtml : settledMdToHtml;
    if (!hasCit) return { html: isMarkdown ? toHtml(normalizedText) : escapeText(normalizedText), markers: [] as CitationMarker[] };
    const markers: CitationMarker[] = [];
    const withTokens = normalizedText.replace(citationMarkerRe(), (match, ...groups) => {
      markers.push(markerParts([match, groups[0], groups[1], groups[2], groups[3]] as unknown as RegExpMatchArray));
      return `JXCITTOKEN${markers.length - 1}JXCITEND`;
    });
    const htmlBase = isMarkdown ? toHtml(withTokens) : escapeText(withTokens);
    const html = htmlBase.replace(/JXCITTOKEN(\d+)JXCITEND/g, (_m, idx) => `<span data-jxcit="${idx}" style="display:inline;vertical-align:baseline;line-height:1"></span>`);
    return { html, markers };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [normalizedText, isMarkdown, hasCit, latexReady, codeRevision]);

  const shouldRenderMermaid = !messageIsStreaming && isMarkdown && hasMermaid(normalizedText);
  const visibleMermaidCharts = shouldRenderMermaid ? mermaidCharts : EMPTY_MERMAID;

  useEffect(() => {
    if (isMarkdown && hasLatex(normalizedText)) void ensureKatexLoaded().then((fresh) => { if (fresh) setLatexReady(true); });
  }, [normalizedText, isMarkdown]);

  useEffect(() => {
    if (!shouldRenderMermaid || !containerRef.current) return;
    const timer = setTimeout(() => { if (containerRef.current) setMermaidCharts(extractMermaidCharts(containerRef.current)); }, 0);
    return () => clearTimeout(timer);
  }, [normalizedText, shouldRenderMermaid]);

  return (
    <div className={`jx-graphemeText ${className ?? ''}`} ref={containerRef}>
      <CitationHtmlBlock html={renderedHtml} markers={markers} citations={citations} streaming={!!messageIsStreaming}
        snapshot={streamingSnapshot} onCitationAction={onCitationAction} />
      {visibleMermaidCharts.map((mc, i) => createPortal(<MermaidBlock key={i} chart={mc.chart} />, mc.element))}
    </div>
  );
}, (p, n) => p.text === n.text && p.isMarkdown === n.isMarkdown && p.messageIsStreaming === n.messageIsStreaming
  && p.streamingSnapshot === n.streamingSnapshot && p.className === n.className
  && p.onCitationAction === n.onCitationAction && sameCitations(p.citations, n.citations));

export default CitationMarkdownBlock;

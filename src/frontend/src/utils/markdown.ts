import { marked, type Tokens } from 'marked';
import DOMPurify from 'dompurify';
import { highlightSyntax, lazyHighlightedHtml } from './syntaxHighlight';
import { syntaxHighlightRevision } from './syntaxHighlighting';
import { wrapTablesWithCopy } from './tableCopy';
import { wrapCodeWithCopy } from './codeCopy';

function escapeCodeHtml(value: string): string {
  return value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

// Configure marked
marked.setOptions({
  breaks: true,
  gfm: true,
});

// Open all markdown links in a new tab
marked.use({
  renderer: {
    link({ href, title, text }: { href: string; title?: string | null; text: string }) {
      // 证据锚点 [锚文本](cite:eN) 借用了 markdown 链接语法，但它**不是可跳转链接**
      // （cite: 不是有效协议，点进去是空白页）。对话区由 CitationMarkdownBlock 在
      // 进 marked 之前就换成占位符、交给 React 渲染带悬浮卡的标注；这里兜住所有
      // 直接调 mdToHtml 的路径（PDF 导出等），渲染成同款静态标注而非 <a>。
      // 容错与 utils/citations 的 citationMarkerRe 保持一致：`cite:` 后允许空白、
      // 锚点前缀 e 允许缺省或大写。收紧成 `^cite:(e\d+)$` 时，`cite: E8` / `cite:8`
      // 这些模型实际写出来的变体会掉进下面的 <a> 分支，变成一个点不开的死链接。
      const citeMatch = /^cite:\s*e?(\d+)\s*$/i.exec(href || '');
      if (citeMatch) {
        const num = citeMatch[1];
        return `<span class="jx-citeRef" data-cite="e${num}">${text}<sup class="jx-citeRef-idx">${num}</sup></span>`;
      }
      // 兜底：任何其它 cite: 开头的 href 也绝不能渲染成 <a> —— cite: 不是可跳转协议，
      // 点开是空白页。退化成纯文本，至少锚文本还在。
      if (/^cite:/i.test(href || '')) return text;
      const titleAttr = title ? ` title="${title}"` : '';
      return `<a href="${href}"${titleAttr} target="_blank" rel="noopener noreferrer">${text}</a>`;
    },
    // Mermaid code blocks → placeholder div (rendered by MermaidBlock component)
    code({ text, lang }: { text: string; lang?: string }) {
      if (lang === 'mermaid') {
        const encoded = btoa(encodeURIComponent(text));
        return `<div class="jx-mermaid" data-chart="${encoded}"></div>`;
      }
      return lazyHighlightedHtml(wrapCodeWithCopy(
        `<pre><code class="hljs${lang ? ` language-${escapeCodeHtml(lang)}` : ''}">${highlightSyntax(text, lang)}</code></pre>`,
      ), lang);
    },
  },
});

// ── LaTeX support via KaTeX (lazy-loaded) ──────────────────────────

let katexModule: typeof import('katex') | null = null;
let katexLoading: Promise<typeof import('katex')> | null = null;
let katexCssInjected = false;

function injectKatexCss() {
  if (katexCssInjected) return;
  katexCssInjected = true;
  // Dynamically import the CSS from the installed katex package (no CDN dependency)
  import('katex/dist/katex.min.css');
}

async function getKatex() {
  if (katexModule) return katexModule;
  if (!katexLoading) {
    katexLoading = import('katex').then((m) => {
      katexModule = m;
      return m;
    });
  }
  return katexLoading;
}

/** Synchronous KaTeX render — returns raw HTML or null if not yet loaded */
function renderKatexSync(expr: string, displayMode: boolean): string | null {
  if (!katexModule) return null;
  try {
    return katexModule.default.renderToString(expr, {
      displayMode,
      throwOnError: false,
      output: 'html',
    });
  } catch {
    return `<code class="jx-katex-error">${expr}</code>`;
  }
}

// ── LaTeX marked extensions ────────────────────────────────────────

// Block-level: $$...$$
const blockLatexExtension = {
  name: 'blockLatex',
  level: 'block',
  start(src: string) { return src.indexOf('$$'); },
  tokenizer(src: string) {
    const match = src.match(/^\$\$([\s\S]+?)\$\$/);
    if (match) {
      return { type: 'blockLatex', raw: match[0], text: match[1].trim() };
    }
    return undefined;
  },
  renderer(token: Tokens.Generic) {
    const html = renderKatexSync(token.text, true);
    if (html) return `<div class="katex-display">${html}</div>`;
    // Fallback: show code until KaTeX loads
    return `<div class="katex-display"><code>${token.text}</code></div>`;
  },
};

// Inline-level: $...$
const inlineLatexExtension = {
  name: 'inlineLatex',
  level: 'inline',
  start(src: string) { return src.indexOf('$'); },
  tokenizer(src: string) {
    // Match $...$ but not $$...$$ and not escaped \$
    const match = src.match(/^\$([^$\n]+?)\$/);
    if (match) {
      return { type: 'inlineLatex', raw: match[0], text: match[1].trim() };
    }
    return undefined;
  },
  renderer(token: Tokens.Generic) {
    const html = renderKatexSync(token.text, false);
    if (html) return html;
    return `<code>${token.text}</code>`;
  },
};

marked.use({ extensions: [blockLatexExtension, inlineLatexExtension] });

// Postprocess: wrap every rendered <table> with a copy-button container
// (rich-HTML copy so pasting into Word keeps a real table — see utils/tableCopy.ts)
marked.use({
  hooks: {
    postprocess(html: string) {
      return wrapTablesWithCopy(html);
    },
  },
  async: false,
});

/** 把简介里的 Markdown 标记剥成纯文本：卡片一行只放得下一句话，不该把 ** 和反引号原样露出来。 */
export function stripMarkdown(md: string | null | undefined): string {
  if (!md) return '';
  return md
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/`([^`]*)`/g, '$1')
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\*\*(.*?)\*\*/g, '$1')
    .replace(/\*(.*?)\*/g, '$1')
    .replace(/~~(.*?)~~/g, '$1')
    .replace(/^\s{0,3}#{1,6}\s+/gm, '')
    .replace(/^\s{0,3}>\s?/gm, '')
    .replace(/^\s*[-*+]\s+/gm, '')
    .replace(/\s+/g, ' ')
    .trim();
}

export function mdToHtml(md: string): string {
  const html = marked.parse(md) as string;
  // Browser output can contain model-authored HTML. Node callers only
  // serialize markup; DOMPurify has no DOM there and marks itself unsupported.
  return DOMPurify.isSupported ? DOMPurify.sanitize(html, { ADD_ATTR: ['target'] }) : html;
}

// Settled message bodies are parsed again every time a conversation is reopened. The output only
// depends on the text, the registered grammars and whether KaTeX is loaded, so remember recent ones.
const SETTLED_CACHE_ENTRIES = 400;
const SETTLED_CACHE_CHARS = 8_000_000;
/** Keyed by the text itself; the grammar revision and KaTeX state live in the entry. */
const settledHtml = new Map<string, { revision: number; katex: boolean; html: string }>();
let settledChars = 0;

/**
 * `mdToHtml` for text that no longer changes (history, finished replies). Do not use it for
 * streaming text: every frame is a new string and would only push useful entries out.
 */
export function settledMdToHtml(md: string): string {
  const revision = syntaxHighlightRevision();
  const katex = !!katexModule;
  const hit = settledHtml.get(md);
  if (hit) {
    settledHtml.delete(md);
    settledChars -= md.length + hit.html.length;
    if (hit.revision === revision && hit.katex === katex) {
      settledHtml.set(md, hit);
      settledChars += md.length + hit.html.length;
      return hit.html;
    }
  }
  const html = mdToHtml(md);
  settledHtml.set(md, { revision, katex, html });
  settledChars += md.length + html.length;
  while (settledHtml.size > SETTLED_CACHE_ENTRIES || settledChars > SETTLED_CACHE_CHARS) {
    const [oldMd, old] = settledHtml.entries().next().value as [string, { html: string }];
    settledHtml.delete(oldMd);
    settledChars -= oldMd.length + old.html.length;
  }
  return html;
}

/**
 * Ensure KaTeX is loaded. Call this after rendering markdown that might
 * contain LaTeX. Returns true if KaTeX was freshly loaded (re-render needed).
 */
export async function ensureKatexLoaded(): Promise<boolean> {
  if (katexModule) return false;
  injectKatexCss();
  await getKatex();
  return true;
}

/** Check if text contains LaTeX markers */
export function hasLatex(text: string): boolean {
  return /\$[^$\n]+?\$/.test(text) || /\$\$[\s\S]+?\$\$/.test(text);
}

/** Check if text contains mermaid code blocks */
export function hasMermaid(text: string): boolean {
  return /```mermaid\b/.test(text);
}

export function parseFrontmatter(content: string): { frontmatter: Record<string, string>; body: string } {
  const frontmatterRegex = /^---\n([\s\S]*?)\n---\n([\s\S]*)$/;
  const match = content.match(frontmatterRegex);

  if (!match) {
    return { frontmatter: {}, body: content };
  }

  const frontmatterText = match[1];
  const body = match[2];
  const frontmatter: Record<string, string> = {};

  frontmatterText.split('\n').forEach(line => {
    const colonIndex = line.indexOf(':');
    if (colonIndex > 0) {
      const key = line.slice(0, colonIndex).trim();
      const value = line.slice(colonIndex + 1).trim();
      frontmatter[key] = value;
    }
  });

  return { frontmatter, body };
}

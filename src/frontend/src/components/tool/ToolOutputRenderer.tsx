import React from 'react';
import { Tag } from 'antd';
import { CheckCircleOutlined } from '@ant-design/icons';
import { renderRetrieveDatasetContent, renderRetrieveLocalKB } from './renderers/KBRenderer';
import { unwrapMcpResult } from './renderers/utils';
import { renderInternetSearch } from './renderers/SearchRenderer';
import { DataView } from './renderers/DataView';
import { t } from '../../i18n';
import { databaseToolSuffix } from '../../utils/databaseTools';
import { MarkdownHtml } from '../common/MarkdownHtml';
import { skillCardName } from '../../utils/skillToolLabel';

interface SqlTable { columns: string[]; rows: unknown[][]; row_count?: number; truncated?: boolean; note?: string; affected_rows?: number; }
type DetailSetter = (modal: { title: string; body: React.ReactNode } | null) => void;

const GENERIC_LIST_KEYS = ['items', 'results', 'events', 'pages', 'records', 'entries', 'data', 'list', 'rows', 'docs'];
const GENERIC_TITLE_KEYS = ['title', '标题', '文件名称', '企业名称', '产品名称', 'name', '名称', 'document_name'];
const GENERIC_SNIPPET_KEYS = ['content', '文件内容', 'snippet', '摘要', 'summary', 'description', 'abstract', 'text'];

const okBadge = (label: React.ReactNode) => (
  <div className="jx-tr-skillBadge"><CheckCircleOutlined style={{ color: '#02B589', fontSize: 14 }} /><span>{label}</span></div>
);
const dbBox = (header: React.ReactNode, children?: React.ReactNode, tone: 'success' | 'error' = 'success') => (
  <div className="jx-tr-db"><div className={`jx-tr-dbHeader ${tone}`}>{header}</div>{children}</div>
);

function firstStr(item: Record<string, unknown>, keys: string[]): string {
  for (const k of keys) {
    const v = item[k];
    if ((typeof v === 'string' || typeof v === 'number') && String(v).trim()) return String(v);
  }
  return '';
}

function findGenericList(raw: unknown): Array<Record<string, unknown>> | null {
  let out = raw;
  if (typeof out === 'string') { try { out = JSON.parse(out); } catch { return null; } }
  if (!out || typeof out !== 'object' || Array.isArray(out)) return null;
  const obj = out as Record<string, unknown>;
  const scopes = obj.result && typeof obj.result === 'object' && !Array.isArray(obj.result) ? [obj, obj.result as Record<string, unknown>] : [obj];
  for (const scope of scopes) {
    for (const key of GENERIC_LIST_KEYS) {
      const val = scope[key];
      if (Array.isArray(val) && val.length > 0 && val.every((x) => x && typeof x === 'object' && !Array.isArray(x))) {
        const items = val as Array<Record<string, unknown>>;
        if (items.some((it) => it.cite_id || firstStr(it, GENERIC_TITLE_KEYS))) return items;
      }
    }
  }
  return null;
}

function renderFilePreview(out: unknown): React.ReactNode {
  const data = (out && typeof out === 'object' ? out : {}) as Record<string, unknown>;
  const name = String(data.name || t('文件'));
  const path = String(data.path || '');
  const mime = String(data.mime_type || '');
  const total = typeof data.total_chars === 'number' ? data.total_chars : null;
  const returned = typeof data.returned_chars === 'number' ? data.returned_chars : null;
  const lineCount = typeof data.line_count === 'number' ? data.line_count : null;
  const preview = String(data.preview || '');
  const extra = (data.extra && typeof data.extra === 'object' ? data.extra : {}) as Record<string, unknown>;

  const chips: string[] = [];
  if (mime) chips.push(mime);
  if (total !== null && total > 0) {
    chips.push(returned !== null && returned !== total
      ? t('已读 {r}/{total} 字', { r: returned.toLocaleString('zh-CN'), total: total.toLocaleString('zh-CN') })
      : t('{n} 字', { n: total.toLocaleString('zh-CN') }));
  } else if (returned !== null && returned > 0) {
    chips.push(t('已读 {n} 字', { n: returned.toLocaleString('zh-CN') }));
  }
  if (lineCount !== null && lineCount > 0) chips.push(t('{n} 行', { n: lineCount }));
  if (data.has_more) chips.push(t('未读完'));
  const sheets = Array.isArray(extra.sheet_names) ? extra.sheet_names.filter((s): s is string => typeof s === 'string') : [];
  if (sheets.length) chips.push(`Sheet：${sheets.join('、')}`);
  if (typeof extra.slide_count === 'number') chips.push(t('共 {n} 页', { n: extra.slide_count }));
  if (typeof extra.slide_index === 'number') chips.push(t('第 {n} 页', { n: extra.slide_index }));
  if (typeof extra.start_line === 'number' && typeof extra.end_line === 'number') chips.push(t('第 {s}-{e} 行', { s: extra.start_line, e: extra.end_line }));
  if (extra.type === 'binary') chips.push(t('二进制文件'));
  if (extra.type === 'too_large') chips.push(t('文件过大'));
  if (typeof extra.size_bytes === 'number') chips.push(t('{n} 字节', { n: extra.size_bytes.toLocaleString('zh-CN') }));
  if (typeof extra.error === 'string' && extra.error) chips.push(t('错误：{msg}', { msg: extra.error }));

  return dbBox(t('文件已读取'), (
    <div className="jx-tr-skillCard">
      <div className="jx-tr-skillHead"><span className="jx-tr-skillName">{name}</span></div>
      {path && <div className="jx-tr-filePath" title={path}>{path}</div>}
      {chips.length > 0 && <div className="jx-tr-skillTags">{chips.map((c, i) => <Tag key={`${c}-${i}`} className="jx-tr-skillTag">{c}</Tag>)}</div>}
      {preview ? <pre className="jx-tr-filePreview"><code>{preview}</code></pre> : <div className="jx-tr-skillEmpty">{t('（无预览内容）')}</div>}
    </div>
  ));
}

function renderLoadSkill(out: unknown): React.ReactNode {
  const data = (out && typeof out === 'object' ? out : {}) as { skill_id?: string; name?: string; description?: string; version?: string; tags?: unknown; detail?: string };
  const name = skillCardName(data) || t('技能');
  const desc = String(data.description || '');
  const version = String(data.version || '');
  const tags = Array.isArray(data.tags) ? data.tags.filter((v): v is string => typeof v === 'string' && !!v) : [];
  const detail = String(data.detail || '');
  return dbBox(t('技能已加载'), (
    <div className="jx-tr-skillCard">
      <div className="jx-tr-skillHead">
        <span className="jx-tr-skillName">{name}</span>
        {version && <span className="jx-tr-skillVersion">v{version}</span>}
      </div>
      {desc && <p className="jx-tr-skillDesc">{desc}</p>}
      {tags.length > 0 && <div className="jx-tr-skillTags">{tags.map((tag, i) => <Tag key={`${tag}-${i}`} className="jx-tr-skillTag">{tag}</Tag>)}</div>}
      {detail ? <MarkdownHtml className="jx-md jx-tr-skillBody" markdown={detail} /> : <div className="jx-tr-skillEmpty">{t('暂无详情')}</div>}
    </div>
  ));
}

function parseSqlTable(out: unknown): SqlTable | null {
  let value = out;
  if (Array.isArray(value) && value.every((b) => b && typeof b === 'object' && typeof (b as { text?: unknown }).text === 'string')) {
    value = value.map((b) => (b as { text: string }).text).join('');
  }
  if (typeof value === 'string') { try { value = JSON.parse(value); } catch { return null; } }
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const v = value as Record<string, unknown>;
  if (!Array.isArray(v.columns) || !Array.isArray(v.rows) || !v.rows.every(Array.isArray)) return null;
  return {
    columns: v.columns.map(String),
    rows: v.rows as unknown[][],
    row_count: typeof v.row_count === 'number' ? v.row_count : undefined,
    truncated: v.truncated === true,
    note: typeof v.note === 'string' ? v.note : undefined,
    affected_rows: typeof v.affected_rows === 'number' ? v.affected_rows : undefined,
  };
}

function renderSqlTable(table: SqlTable): React.ReactNode {
  const count = table.row_count ?? table.rows.length;
  const parts = [
    table.affected_rows !== undefined ? t('影响 {n} 行', { n: table.affected_rows }) : '',
    table.columns.length ? (table.truncated ? t('{n} 行（已截断）', { n: count }) : t('{n} 行', { n: count })) : '',
    table.note || '',
  ].filter(Boolean);
  return (
    <div className="jx-tr-db">
      {parts.length > 0 && <div className="jx-tr-dbHeader success">{parts.join(' · ')}</div>}
      {table.columns.length > 0 && table.rows.length > 0 && (
        <div className="jx-tr-tableWrap">
          <table className="jx-tr-table">
            <thead><tr>{table.columns.map((c, i) => <th key={i}>{c}</th>)}</tr></thead>
            <tbody>
              {table.rows.map((row, ri) => (
                <tr key={ri}>{table.columns.map((_, ci) => <td key={ci}>{row[ci] == null ? '—' : typeof row[ci] === 'object' ? JSON.stringify(row[ci]) : String(row[ci])}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}


export function renderToolOutputBody(toolName: string, out: unknown, setDetailModal: DetailSetter, highlight?: string): React.ReactNode {
  out = unwrapMcpResult(out);
  const empty = (msg: string) => <div className="jx-tr-empty">{msg}</div>;

  if (toolName === 'load_skill') return renderLoadSkill(out);
  if (toolName === 'load_plugin') {
    const obj = out && typeof out === 'object' ? (out as Record<string, unknown>) : null;
    const raw = typeof out === 'string' ? out : typeof obj?.result === 'string' ? obj.result : typeof obj?.text === 'string' ? obj.text : String(out ?? '');
    return raw.trim() ? dbBox(t('插件已加载'), <MarkdownHtml className="jx-md jx-tr-skillBody" markdown={raw} />) : empty(t('暂无详情'));
  }
  if (toolName === 'view_text_file' || toolName === 'read_artifact' || toolName === 'Read') return renderFilePreview(out);
  if (databaseToolSuffix(toolName)) {
    const table = parseSqlTable(out);
    if (table) return renderSqlTable(table);
  }
  if (toolName === 'list_datasets') {
    const data = (out && typeof out === 'object' ? out : {}) as Record<string, unknown>;
    const publicDs = Array.isArray(data.public_datasets) ? data.public_datasets : [];
    const privateDs = Array.isArray(data.private_datasets) ? data.private_datasets : [];
    if (!publicDs.length && !privateDs.length) return empty(t('暂无可用知识库'));
    const renderTable = (title: string, items: any[], idKey: string) => items.length ? (
      <div style={{ marginBottom: 16 }}>
        <div className="jx-tr-dbHeader success" style={{ marginBottom: 8 }}>{title}（{t('{n} 个', { n: items.length })}）</div>
        <div className="jx-tr-tableWrap">
          <table className="jx-tr-table">
            <thead><tr><th style={{ width: 40 }}>{t('序号')}</th><th>{t('名称')}</th><th>{t('简介')}</th><th style={{ width: 60 }}>{t('文档数')}</th><th>{t('包含文档')}</th></tr></thead>
            <tbody>
              {items.map((item, idx) => {
                const name = String(item.name || ''), desc = String(item.description || '—'), docCount = item.document_count ?? 0;
                const docTitles: string[] = Array.isArray(item.document_titles) ? item.document_titles : [];
                const docDisplay = docTitles.length ? docTitles.slice(0, 5).join('、') + (docTitles.length > 5 ? ` ${t('等 {n} 个', { n: docTitles.length })}` : '') : '—';
                const rows: Array<[string, React.ReactNode]> = [
                  ['ID', <span style={{ fontFamily: 'monospace', fontSize: 12 }}>{item[idKey] || '—'}</span>],
                  [t('名称'), name],
                  [t('类型'), item.type === 'public' ? t('公有知识库') : t('私有知识库')],
                  [t('简介'), desc],
                  [t('文档数量'), docCount],
                ];
                const openDetail = () => setDetailModal({
                  title: name || t('知识库详情'),
                  body: (
                    <div className="jx-tr-detailScroll"><div className="jx-tr-detailKV">
                      {rows.map(([k, v]) => <div key={k} className="jx-tr-detailKVRow"><span className="jx-tr-detailKVKey">{k}</span><span className="jx-tr-detailKVValue">{v}</span></div>)}
                      {docTitles.length > 0 && (
                        <div className="jx-tr-detailKVRow">
                          <span className="jx-tr-detailKVKey">{t('包含文档')}</span>
                          <div className="jx-tr-detailKVValue">{docTitles.map((dt, i) => <div key={i} style={{ padding: '2px 0', borderBottom: '1px solid rgba(0,0,0,.06)' }}>{i + 1}. {dt}</div>)}</div>
                        </div>
                      )}
                    </div></div>
                  ),
                });
                return (
                  <tr key={idx} onClick={openDetail} style={{ cursor: 'pointer' }} title={t('点击查看详情')}>
                    <td>{idx + 1}</td><td><strong>{name}</strong></td>
                    <td>{desc.length > 60 ? desc.slice(0, 60) + '…' : desc}</td>
                    <td style={{ textAlign: 'center' }}>{docCount}</td>
                    <td style={{ fontSize: 12, color: '#808080' }}>{docDisplay}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
    ) : null;
    return <div className="jx-tr-db">{renderTable(t('公有知识库'), publicDs, 'dataset_id')}{renderTable(t('私有知识库'), privateDs, 'kb_id')}</div>;
  }

  if (toolName === 'retrieve_dataset_content') return renderRetrieveDatasetContent(out, setDetailModal);
  if (toolName === 'retrieve_local_kb') return renderRetrieveLocalKB(out, setDetailModal);
  if (toolName === 'internet_search') return renderInternetSearch(out);
  if (toolName === 'word_create_from_markdown' || toolName === 'export_report_to_docx' || toolName === 'export_table_to_excel') {
    return okBadge(toolName === 'export_table_to_excel' ? t('Excel 表格已生成') : t('Word 报告已生成'));
  }
  if (toolName === 'web_fetch') {
    let domain = '';
    try { domain = new URL((out as any)?.url || '').hostname; } catch { /* noop */ }
    return okBadge(domain ? t('网页内容已获取（{domain}）', { domain }) : t('网页内容已获取'));
  }
  if (toolName === 'call_subagent') {
    const agentName = (out as any)?.agent_name || (out as any)?.name || '';
    return okBadge(agentName ? t('智能体「{name}」已完成', { name: agentName }) : t('智能体已完成'));
  }
  if (toolName === 'Bash' || toolName === 'bash') {
    const data = (out && typeof out === 'object' ? out : {}) as any;
    const exitCode = typeof data.exit_code === 'number' ? data.exit_code : null;
    const isError = !!data.error || (exitCode !== null && exitCode !== 0);
    const displayText = data.error || (data.stdout || data.stderr ? `${data.stdout || ''}${data.stderr ? `\n--- stderr ---\n${data.stderr}` : ''}` : '') || (typeof out === 'string' ? out : '');
    return dbBox(<>
      {isError ? t('命令执行失败') : t('命令执行完成')}
      {exitCode !== null && <span style={{ marginLeft: 8, fontSize: 12, opacity: .6 }}>(exit={exitCode})</span>}
      {typeof data.execution_time_ms === 'number' && <span style={{ marginLeft: 8, fontSize: 12, opacity: .6 }}>({(data.execution_time_ms / 1000).toFixed(2)}s)</span>}
    </>, displayText ? <DataView value={displayText} focus={highlight} maxHeight={340} /> : null, isError ? 'error' : 'success');
  }
  if (toolName === 'sandbox_put_artifact' || toolName === 'sandbox_get_artifact') {
    const data = (out && typeof out === 'object' ? out : {}) as any;
    if (data.error || data.ok === false) {
      return dbBox(toolName === 'sandbox_put_artifact' ? t('写入文件失败') : t('保存文件失败'), <DataView value={data.error || data} maxHeight={260} />, 'error');
    }
    if (toolName === 'sandbox_put_artifact') return okBadge(t('已写入沙盒：{path}（{size} B）', { path: data.dest_path, size: data.size ?? 0 }));
    return dbBox(t('已生成文件'), (
      <div style={{ padding: '8px 12px' }}>
        {data.url ? <a href={data.url} target="_blank" rel="noopener noreferrer">{data.name || t('下载文件')}</a> : <span>{data.name || ''}</span>}
        {typeof data.size === 'number' && <span style={{ marginLeft: 8, opacity: .6 }}>({data.size} B)</span>}
      </div>
    ));
  }

  const genericItems = findGenericList(out);
  if (genericItems) {
    return dbBox(t('工具执行完成'), (
      <div className="jx-tr-kbList">
        {genericItems.map((item, idx) => {
          const title = firstStr(item, GENERIC_TITLE_KEYS) || t('第 {n} 条', { n: idx + 1 });
          const snippet = firstStr(item, GENERIC_SNIPPET_KEYS);
          const citeId = typeof item.cite_id === 'string' ? item.cite_id : '';
          return (
            <div key={idx} className="jx-tr-kbItem jx-tr-kbItem--clickable" title={t('点击查看详情')} onClick={() => setDetailModal({ title, body: <DataView value={item} maxHeight={520} /> })}>
              <div className="jx-tr-kbDocName"><span className="jx-tr-kbIdx">{idx + 1}</span>{title}{citeId && <span className="jx-tr-citeTag">{citeId}</span>}</div>
              {snippet && <div className="jx-tr-kbPreview"><div className="jx-tr-kbContent">{snippet.length > 90 ? snippet.slice(0, 90) + '…' : snippet}</div></div>}
            </div>
          );
        })}
      </div>
    ));
  }

  const fallbackStr = typeof out === 'string' ? out : out && typeof out === 'object' ? JSON.stringify(out, null, 2) : String(out ?? '');
  if (fallbackStr) {
    const wholeCiteId = out && typeof out === 'object' && typeof (out as any).cite_id === 'string' ? String((out as any).cite_id) : '';
    return dbBox(<>{t('工具执行完成')}{wholeCiteId && <span className="jx-tr-citeTag">{wholeCiteId}</span>}</>, <DataView value={out} focus={highlight} />);
  }
  return okBadge(t('工具执行完成'));
}

import { useCallback, useContext, useMemo, useRef, useState, type ReactNode } from 'react';
import { Button, Checkbox, type MenuProps } from 'antd';
import { ArrowLeft, ChevronDown, ChevronRight } from 'lucide-react';
import { t } from '../../../i18n';
import { MarkdownHtml } from '../../common/MarkdownHtml';
import { AskCard, IconButton, MoreMenu, Row, SearchAction, confirmAction } from '../../ui';
import type { LibrarySelection, LibraryGroup } from './selection';
import { DetailContext } from './unsavedGuard';

const ROW_STEP = 200;

/** 只留前 limit 行（折叠的分组展开前不占名额），返回还没画的行数。 */
function capRows(groups: LibraryGroup[], limit: number): { shown: LibraryGroup[]; hidden: number } {
  let left = limit, hidden = 0;
  const shown = groups.flatMap(group => {
    if (group.folded) return [group];
    const rows = group.rows.slice(0, Math.max(0, left));
    hidden += group.rows.length - rows.length;
    left -= rows.length;
    return rows.length ? [{ ...group, rows }] : [];
  });
  return { shown, hidden };
}

interface CapabilityLibraryProps {
  title: ReactNode;
  /** 清单标题下面的分段切换，例如「已安装 / 市场」 */
  tabs?: ReactNode;
  /** 分类筛选等，放在分段切换下面 */
  filter?: ReactNode;
  search?: { value: string; onChange: (value: string) => void; placeholder?: string };
  /** 标题行最右边：新建按钮 */
  actions?: ReactNode;
  /** 清单最上方的提示卡片 */
  notice?: ReactNode;
  groups: LibraryGroup[];
  selection: LibrarySelection;
  /** 批量选择；传了就在每行前面显示勾选框 */
  checks?: { ids: string[]; onToggle: (id: string, checked: boolean) => void };
  loading?: boolean;
  error?: string | null;
  onRetry?: () => void;
  /** 清单为空时显示的内容 */
  empty?: ReactNode;
  /** 右侧详情，通常是 LibraryDetail */
  children?: ReactNode;
}

/** 智能体、技能、连接器、插件共用的版面：左边清单，右边详情。平台和后台都用它，已安装和市场也都用它。 */
export function CapabilityLibrary({ title, tabs, filter, search, actions, notice, groups, selection, checks, loading, error, onRetry, empty, children }: CapabilityLibraryProps) {
  // 清单很长（市场几百项）时先画前 ROW_STEP 行，点「显示更多」再接着画；勾选状态用 Set 查
  const [limit, setLimit] = useState(ROW_STEP);
  const { shown, hidden } = useMemo(() => capRows(groups.filter(group => group.rows.length > 0), limit), [groups, limit]);
  const checked = useMemo(() => new Set(checks?.ids), [checks?.ids]);
  const waiting = !!loading && shown.length === 0;
  const unsaved = useRef<(() => boolean) | null>(null);
  const watch = useCallback((isDirty: () => boolean) => { unsaved.current = isDirty; return () => { unsaved.current = null; }; }, []);
  const leave = (next: () => void) => {
    if (!unsaved.current?.()) { next(); return; }
    confirmAction({ title: t('有未保存的修改'), okText: t('不保存'), cancelText: t('继续编辑'), okButtonProps: { danger: true }, onOk: next });
  };
  const guarded: LibrarySelection = { ...selection, select: id => { if (id !== selection.id || !selection.open) leave(() => selection.select(id)); }, close: () => leave(selection.close) };
  return <div className={`jx-lib${selection.open ? ' is-detail' : ''}`}>
    <section className="jx-libList" aria-busy={waiting || undefined}>
      <header className="jx-libHead">
        <h1>{title}</h1>
        {search && <SearchAction {...search} />}
        {actions}
      </header>
      {(tabs || filter) && <div className="jx-libTabs">{tabs}{filter}</div>}
      <div className="jx-libRows">
        {notice}
        {error && <AskCard title={error} actions={onRetry && <Button type="primary" size="small" onClick={onRetry}>{t('重试')}</Button>} />}
        {waiting ? <ListSkeleton />
          : shown.map(group => <LibraryGroupView key={group.key} group={group} selection={guarded} checks={checks} checked={checked} />)}
        {!waiting && hidden > 0 && <Button type="text" size="small" onClick={() => setLimit(limit + ROW_STEP)}>{t('显示更多（还有 {n} 项）', { n: hidden })}</Button>}
        {!waiting && !error && shown.length === 0 && empty}
      </div>
    </section>
    <section className="jx-libDetail">
      <DetailContext.Provider value={{ close: guarded.close, watch }}>{waiting ? <DetailSkeleton /> : children}</DetailContext.Provider>
    </section>
  </div>;
}

function LibraryGroupView({ group, selection, checks, checked }: { group: LibraryGroup; checked: Set<string> } & Pick<CapabilityLibraryProps, 'selection' | 'checks'>) {
  const [unfolded, setUnfolded] = useState(false);
  const visible = !group.folded || unfolded || group.rows.some(row => row.id === selection.id);
  return <>
    {group.folded
      ? <button type="button" className="jx-libGroup" aria-expanded={visible} onClick={() => setUnfolded(!visible)}>
        {group.title}<span>{group.rows.length}</span>{visible ? <ChevronDown /> : <ChevronRight />}
      </button>
      : group.title && <h2 className="jx-libGroup">{group.title}</h2>}
    {visible && group.rows.map(row => <Row key={row.id} title={row.name} detail={row.note} error={row.error}
      selected={row.id === selection.id} onClick={() => selection.select(row.id)}
      icon={checks || row.icon ? <>
        {checks && <span onClick={event => event.stopPropagation()}><Checkbox aria-label={row.name} checked={checked.has(row.id)} onChange={event => checks.onToggle(row.id, event.target.checked)} /></span>}
        {row.icon}
      </> : undefined}
      actions={row.action || row.menu?.length ? <>{row.action && <span onClick={() => selection.select(row.id)}>{row.action}</span>}{!!row.menu?.length && <MoreMenu items={row.menu} />}</> : undefined} />)}
  </>;
}

interface LibraryDetailProps {
  icon?: ReactNode;
  title: ReactNode;
  /** 标题后面的按钮，主按钮在前 */
  actions?: ReactNode;
  /** ⋯ 菜单 */
  menu?: MenuProps['items'];
  /** 第二层内容（变更记录、某个工具）返回上一层 */
  onBack?: () => void;
  /** 内容是表格时放宽 */
  wide?: boolean;
  /** 固定在底部的输入框 */
  footer?: ReactNode;
  children?: ReactNode;
}

export function LibraryDetail({ icon, title, actions, menu, onBack, wide, footer, children }: LibraryDetailProps) {
  const { close } = useContext(DetailContext);
  return <div className={`jx-libPane${wide ? ' is-wide' : ''}`}>
    <div className="jx-libBody">
      <header className="jx-libTitle">
        <span className={onBack ? undefined : 'jx-libClose'}><IconButton label={t('返回')} icon={<ArrowLeft />} onClick={onBack ?? close} /></span>
        {icon && <span className="jx-libIcon">{icon}</span>}
        {typeof title === 'string' ? <h1 title={title}>{title}</h1> : title}
        {actions}
        {!!menu?.length && <MoreMenu items={menu} />}
      </header>
      {children}
    </div>
    {footer && <div className="jx-libFoot">{footer}</div>}
  </div>;
}

/** 详情里的名称加内容的清单；没有内容的行自动省略。 */
export function LibraryFacts({ items }: { items: Array<{ label: string; value?: ReactNode }> }) {
  const shown = items.filter(item => item.value !== undefined && item.value !== null && item.value !== '');
  if (!shown.length) return null;
  return <dl className="jx-libFacts">{shown.map(item => <div key={item.label}><dt>{item.label}</dt><dd>{item.value}</dd></div>)}</dl>;
}

/** 详情里的一段：小标题加内容。 */
export function LibrarySection({ title, children }: { title: ReactNode; children: ReactNode }) {
  return <section className="jx-libSection"><h2>{title}</h2>{children}</section>;
}

/** 说明正文（Markdown）。 */
export function LibraryProse({ markdown }: { markdown?: string | null }) {
  return markdown?.trim() ? <MarkdownHtml className="jx-md jx-libProse" markdown={markdown} /> : null;
}

function ListSkeleton() {
  return <div className="jx-libSkeleton" role="status" aria-label={t('加载中…')}>
    {[42, 28, 50, 36, 34, 26, 46, 38, 52, 30].map((width, index) => <div key={index}><i /><i style={{ width: `${width}%` }} /></div>)}
  </div>;
}

function DetailSkeleton() {
  return <div className="jx-libPane"><div className="jx-libBody jx-libSkeleton" aria-hidden="true">
    {[34, 94, 87, 91, 60].map((width, index) => <i key={index} style={{ width: `${width}%` }} />)}
  </div></div>;
}

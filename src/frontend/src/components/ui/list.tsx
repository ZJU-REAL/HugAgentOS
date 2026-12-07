import type { KeyboardEvent, ReactNode } from 'react';
import { Button } from 'antd';
import { t } from '../../i18n';

interface SectionProps { title?: ReactNode; extra?: ReactNode; children: ReactNode; className?: string }

/** 内容分组：一行标题加内容。里面是 boxed 列表时，标题加深，像设置页的分组名。 */
export function Section({ title, extra, children, className = '' }: SectionProps) {
  return <section className={`jx-section ${className}`}>
    {(title || extra) && <header className="jx-sectionHead">{title && <h2>{title}</h2>}{extra}</header>}
    {children}
  </section>;
}

interface ListProps {
  children: ReactNode;
  className?: string;
  /** 像表格一样对齐：名称一列定宽（CSS 变量 --row-title），说明占满其余 */
  cols?: boolean;
  /** 在 cols 基础上，版心变窄时说明换到第二行 */
  stack?: boolean;
  /** 模块主页面的列表：细边框圆角卡片，行之间一条分隔线。侧栏、树、弹窗里的列表不用 */
  boxed?: boolean;
}

/** 列表。默认无边框；boxed 时装进一张分组卡片。 */
export function List({ children, className = '', cols, stack, boxed }: ListProps) {
  return <div className={`jx-list${cols || stack ? ' jx-list--cols' : ''}${stack ? ' jx-list--stack' : ''}${boxed ? ' jx-list--boxed' : ''} ${className}`}>{children}</div>;
}

interface RowProps {
  title: ReactNode;
  /** 只放能区分各行的图标；每行都一样就不放 */
  icon?: ReactNode;
  /** 名称后面的灰字，例如失败原因、归属 */
  detail?: ReactNode;
  /** 行尾固定信息：时间、数量、开关 */
  end?: ReactNode;
  /** 悬停或聚焦时才出现的操作，出现时替换 end */
  actions?: ReactNode;
  selected?: boolean;
  muted?: boolean;
  error?: boolean;
  onClick?: () => void;
  className?: string;
}

export function Row({ title, icon, detail, end, actions, selected, muted, error, onClick, className = '' }: RowProps) {
  const open = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.target === event.currentTarget && (event.key === 'Enter' || event.key === ' ')) { event.preventDefault(); onClick?.(); }
  };
  return <div className={`jx-row${selected ? ' is-on' : ''}${muted ? ' is-muted' : ''}${onClick ? ' is-link' : ''}${actions ? ' has-actions' : ''} ${className}`}
    onClick={onClick} onKeyDown={onClick ? open : undefined} role={onClick ? 'button' : undefined} tabIndex={onClick ? 0 : undefined}
    aria-current={selected || undefined}>
    {icon && <span className="jx-rowIcon">{icon}</span>}
    <span className="jx-rowTitle">{title}</span>
    {detail && <span className={`jx-rowDetail${error ? ' is-error' : ''}`}>{detail}</span>}
    {end && <span className="jx-rowEnd">{end}</span>}
    {/* layout-ok: short hover actions inside a single-line row */}
    {actions && <span className="jx-rowActions" onClick={event => event.stopPropagation()}>{actions}</span>}
  </div>;
}

/** 设置分组：细边框，一行一项，左边名称右边控件。 */
export function Group({ children, className = '' }: { children: ReactNode; className?: string }) {
  return <div className={`jx-group ${className}`}>{children}</div>;
}

export function GroupRow({ label, children, onClick }: { label: ReactNode; children?: ReactNode; onClick?: () => void }) {
  return <div className="jx-groupRow" onClick={onClick}>
    <span className="jx-groupLabel">{label}</span>
    {children && <span className="jx-groupValue">{children}</span>}
  </div>;
}

interface AskCardProps { title: ReactNode; children?: ReactNode; actions?: ReactNode; className?: string }

/** 需要用户决定的事：标题写后果，一个蓝色按钮。确认、提问、计划、选择都用它；处理完收成一行灰字。 */
export function AskCard({ title, children, actions, className = '' }: AskCardProps) {
  return <section className={`jx-ask ${className}`}>
    <h2>{title}</h2>
    {children && <div className="jx-askBody">{children}</div>}
    {actions && <div className="jx-askActions">{actions}</div>}
  </section>;
}

/** 空、出错、没权限：一句话加一个能解决它的按钮，没有插图。inline 时文字和按钮排成一行。 */
export function Blank({ title, detail, action, onRetry, error, inline }: {
  title: ReactNode; detail?: ReactNode; action?: ReactNode; /** 出错后给一个「重试」按钮 */ onRetry?: () => void; error?: boolean; inline?: boolean;
}) {
  const retry = onRetry && <Button size={inline ? 'small' : undefined} onClick={onRetry}>{t('重试')}</Button>;
  return <div className={`jx-blank${inline ? ' is-inline' : ''}`} role={error ? 'alert' : 'status'}><strong>{title}</strong>{detail && <span>{detail}</span>}{action ?? retry}</div>;
}

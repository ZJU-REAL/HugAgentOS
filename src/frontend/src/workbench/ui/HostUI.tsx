import type {ComponentProps, ReactNode} from 'react';
import {Button} from 'antd';
import './host-ui.css';

/**
 * The workbench host's only UI layer. Workbench components never render raw
 * <button>/<input>/<select>/<textarea>: `npm run check:controls` rejects them
 * outside this folder, so every host surface inherits the v2 tokens and the
 * antd theme (dark mode included) instead of browser defaults.
 *
 * Status/alert roles are explicit so browser tests and screen readers address
 * these by role and label.
 */

type ButtonTone = 'primary' | 'secondary' | 'text' | 'danger';
interface HostButtonProps extends Omit<ComponentProps<typeof Button>, 'type' | 'htmlType' | 'variant' | 'color' | 'danger'> {
  /** One primary per view. Secondary is a filled neutral button; v2 has no outlined buttons. */
  tone?: ButtonTone;
  submit?: boolean;
}
export function HostButton({tone = 'secondary', submit, size, className, ...props}: HostButtonProps) {
  const look = tone === 'primary' ? {type: 'primary' as const}
    : tone === 'text' ? {type: 'text' as const}
    : tone === 'danger' ? {type: 'text' as const, danger: true}
    : {color: 'default' as const, variant: 'filled' as const};
  // autoInsertSpace off: "重试" must not become "重 试" (visible text and accessible name).
  return <Button {...look} {...props} size={size ?? 'middle'} autoInsertSpace={false}
    htmlType={submit ? 'submit' : 'button'} className={'jx-hostButton' + (className ? ' ' + className : '')} />;
}

type NoticeTone = 'info' | 'loading' | 'success' | 'warning' | 'error';
interface HostNoticeProps {
  tone?: NoticeTone;
  /** page: the whole surface is this state (loading, denied, failed); inline: a line inside a form or panel. */
  placement?: 'inline' | 'page';
  children: ReactNode;
  actions?: ReactNode;
}
/** Errors are alerts; everything else is a polite status. One line of text, no spinner. */
export function HostNotice({tone = 'info', placement = 'inline', children, actions}: HostNoticeProps) {
  return <div role={tone === 'error' ? 'alert' : 'status'}
    className={'jx-hostNotice jx-hostNotice--' + tone + ' jx-hostNotice--' + placement}>
    <div className="jx-hostNotice-body">{children}</div>
    {actions && <HostToolbar>{actions}</HostToolbar>}
  </div>;
}

function HostToolbar({children}: {children: ReactNode}) {
  return <div className="jx-hostToolbar">{children}</div>;
}

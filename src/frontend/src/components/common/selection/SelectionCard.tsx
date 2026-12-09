import { useState, type ReactNode } from 'react';
import { Button } from 'antd';
import { t } from '../../../i18n';

export interface SelectionCardProps {
  placeholder?: string;
  submitLabel?: string;
  /** Receives what was typed; empty when the passage is taken as it is. */
  onSubmit: (request: string) => void;
  /** Quick actions, left of the submit button. */
  children?: ReactNode;
}

/** “Say how this should change”, with quick actions: used for text, cells and images alike. */
export function SelectionCard({ placeholder = t('输入修改要求'), submitLabel = t('加到对话'), onSubmit, children }: SelectionCardProps) {
  const [request, setRequest] = useState('');
  return <form className="jx-selectionCard" onSubmit={event => { event.preventDefault(); onSubmit(request.trim()); }}>
    <input className="jx-selectionCard-input" value={request} placeholder={placeholder} aria-label={placeholder} onChange={event => setRequest(event.target.value)} />
    <div>{children}<Button type="primary" size="small" htmlType="submit">{submitLabel}</Button></div>
  </form>;
}

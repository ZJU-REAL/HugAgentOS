import { useState } from 'react';
import { Button, Input } from 'antd';
import { t } from '../../i18n';

interface InlineEditProps { label: string; value: string; onSave: (text: string) => Promise<void>; onClose: () => void }

/** 在原地改一段文字：回车保存，Esc 取消。 */
export function InlineEdit({ label, value, onSave, onClose }: InlineEditProps) {
  const [text, setText] = useState(value);
  const [saving, setSaving] = useState(false);
  async function save() {
    if (!text.trim() || saving) return;
    setSaving(true);
    try { await onSave(text.trim()); onClose(); } catch { setSaving(false); }
  }
  return <div className="jx-memEdit">
    <Input.TextArea autoFocus aria-label={label} value={text} disabled={saving} autoSize={{ minRows: 1, maxRows: 6 }}
      onChange={event => setText(event.target.value)}
      onKeyDown={event => {
        if (event.key === 'Escape') onClose();
        if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); void save(); }
      }} />
    <div className="jx-memEditActions">{/* layout-ok: the two buttons sit on their own line */}
      <Button type="text" size="small" disabled={saving} onClick={onClose}>{t('取消')}</Button>
      <Button type="primary" size="small" loading={saving} disabled={!text.trim()} onClick={() => void save()}>{t('保存')}</Button>
    </div>
  </div>;
}

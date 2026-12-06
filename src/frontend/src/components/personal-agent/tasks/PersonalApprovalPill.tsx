import { useState } from 'react';
import { Button, Dropdown, message } from 'antd';
import { Check, ChevronDown, LoaderCircle, Shield } from 'lucide-react';
import { personalApi, errorText, type ApprovalMode } from '../api';
import { t } from '../../../i18n';

const MODES: { key: ApprovalMode; label: string; detail: string }[] = [
  { key: 'ask', label: '逐项确认', detail: '每一步都问' },
  { key: 'auto', label: '只问重要的', detail: '发邮件、删除会话仍会问' },
  { key: 'full', label: '全部允许', detail: '什么都不问' },
];

/** How much the agent asks before it acts; sits in the composer. */
export function PersonalApprovalPill({ mode = 'ask', onChange }: { mode?: ApprovalMode; onChange: () => Promise<void> }) {
  const [saving, setSaving] = useState<ApprovalMode>();
  const current = MODES.find(item => item.key === mode) || MODES[0];
  async function apply(next: ApprovalMode) {
    if (next === mode || saving) return;
    setSaving(next);
    try { await personalApi.settings({ approval_mode: next }); await onChange(); }
    catch (exc) { message.error(errorText(exc)); }
    finally { setSaving(undefined); }
  }
  return <Dropdown trigger={['click']} placement="topRight" menu={{ items: MODES.map(item => ({
    key: item.key, onClick: () => void apply(item.key),
    label: <span className="pa-mode"><span>{t(item.label)}</span><small>{t(item.detail)}</small>
      {saving === item.key ? <LoaderCircle className="pa-spin" /> : mode === item.key && !saving && <Check />}</span>,
  })) }}>
    <Button type="text" size="small" className="pa-mode-button" aria-busy={!!saving} aria-label={t('操作权限：{label}，点击切换', { label: t(current.label) })}>
      <Shield /><span>{t(current.label)}</span><ChevronDown />
    </Button>
  </Dropdown>;
}

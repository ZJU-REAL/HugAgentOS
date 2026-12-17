import { useState } from 'react';
import { Checkbox, Input, Modal, Select } from 'antd';
import { t } from '../../i18n';
import { apiKeyExpiryOptions, expiryToDays, type ApiKeyExpiry } from './apiKeyExpiry';
import { DEFAULT_API_KEY_EXPIRY } from '../../constants/settings';

export interface CreateApiKeyInput {
  name: string;
  expiryDays: number | null;
  gateway: boolean;
}

/** 新建密钥卡片：个人设置、智能体和项目共用。gateway 为 true 时多一项“允许调用模型网关”。 */
export function CreateApiKeyModal({ open, gateway = false, loading, onClose, onSubmit }: {
  open: boolean;
  gateway?: boolean;
  loading?: boolean;
  onClose: () => void;
  onSubmit: (input: CreateApiKeyInput) => void;
}) {
  const [name, setName] = useState('');
  const [expiry, setExpiry] = useState<ApiKeyExpiry>(DEFAULT_API_KEY_EXPIRY);
  const [forGateway, setForGateway] = useState(false);
  const submit = () => {
    if (loading) return;
    onSubmit({ name: name.trim() || 'API Key', expiryDays: expiryToDays(expiry), gateway: gateway && forGateway });
  };
  // 每次打开都从默认值开始
  const reset = () => { setName(''); setExpiry(DEFAULT_API_KEY_EXPIRY); setForGateway(false); };
  return <Modal open={open} title={t('创建密钥')} width={440} centered destroyOnHidden afterOpenChange={visible => { if (!visible) reset(); }}
    okText={t('创建')} cancelText={t('取消')} cancelButtonProps={{ type: 'text' }} confirmLoading={loading}
    onOk={submit} onCancel={onClose}>
    <div className="jx-setForm jx-keyCreate">
      <div className="jx-setRow"><label className="jx-setRowLabel" htmlFor="jx-keyName">{t('名称')}</label>
        <div className="jx-setRowBody"><Input id="jx-keyName" autoFocus value={name} maxLength={128} placeholder="API Key"
          onChange={event => setName(event.target.value)} onPressEnter={submit} /></div></div>
      <div className="jx-setRow"><span className="jx-setRowLabel">{t('有效期')}</span>
        <div className="jx-setRowBody"><Select value={expiry} aria-label={t('有效期')} onChange={setExpiry} options={apiKeyExpiryOptions()} /></div></div>
      {gateway && <div className="jx-setRow"><span className="jx-setRowLabel" />
        <div className="jx-setRowBody">
          <Checkbox checked={forGateway} onChange={event => setForGateway(event.target.checked)}>{t('允许调用模型网关')}</Checkbox>
        </div></div>}
    </div>
  </Modal>;
}

import { useState } from 'react';
import { Button, Input } from 'antd';
import { IconButton } from '../ui';
import { ArrowLeft } from 'lucide-react';
import { PromptsEditor } from './PromptsEditor';
import { promptFetch } from './promptApi';
import { t } from '../../i18n';

/** 社区版的提示词页面：用当前管理员登录，或者填访问令牌。 */
export default function PromptConfigPage() {
  const [token, setToken] = useState('');
  const [authorized, setAuthorized] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const enter = async () => {
    setLoading(true);
    try { await promptFetch(token, '/v1/admin/prompts/kinds'); setAuthorized(true); setError(''); } catch (reason) { setError((reason as Error).message); } finally { setLoading(false); }
  };
  if (authorized) return <main className="jx-promptPage"><PromptsEditor token={token} tabs={<IconButton label={t('返回应用')} icon={<ArrowLeft />} href="/" />} /></main>;
  return <main className="jx-promptSignIn"><h1>{t('提示词')}</h1>
    <Input.Password autoFocus value={token} onChange={event => setToken(event.target.value)} placeholder={t('访问令牌（管理员已登录时可不填）')} onPressEnter={() => void enter()} />
    <div><Button type="primary" loading={loading} onClick={() => void enter()}>{t('进入')}</Button><Button type="text" href="/">{t('返回应用')}</Button></div>
    {error && <p role="alert" className="jx-promptError">{error}</p>}</main>;
}

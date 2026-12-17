import { useRef, useState } from 'react';
import { Button, Input, Popover, message } from 'antd';
import { Image, Pencil } from 'lucide-react';
import { IconButton } from '../../ui';
import { AVATAR_PRESETS, presetOf, resizeAvatar } from '../shared/avatarPresets';
import { PersonalAvatar } from '../shared/PersonalAvatar';
import { type PersonalAgent } from '../api';
import { t } from '../../../i18n';
import { DEFAULT_AGENT_NAME, MAX_NAME_LENGTH } from '../../../constants/personalAgent';

/** Name and avatar, changed in place. Uploads are cropped and shrunk in the browser. */
export function AgentIdentity({ agent, save }: { agent: PersonalAgent; save: (patch: Record<string, unknown>) => Promise<void> }) {
  const name = agent.config.name || DEFAULT_AGENT_NAME;
  const [draft, setDraft] = useState<string>();
  const [problem, setProblem] = useState('');
  const [picking, setPicking] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const current = presetOf(agent.config.avatar)?.id;

  async function upload(file?: File) {
    if (input.current) input.current.value = '';
    if (!file) return;
    if (!file.type.startsWith('image/')) { setProblem(t('请选择图片文件')); return; }
    try { const avatar = await resizeAvatar(file); setProblem(''); setPicking(false); await save({ avatar }); }
    catch { setProblem(t('无法读取该图片')); }
  }
  async function rename() {
    const next = draft?.trim();
    setDraft(undefined);
    if (next !== undefined && next !== name) { await save({ name: next || DEFAULT_AGENT_NAME }); message.success(t('已重命名')); }
  }
  return <div className="pa-identity">
    <Popover trigger="click" placement="bottomLeft" arrow={false} open={picking} onOpenChange={setPicking} content={<div className="pa-avatars">
      <div role="radiogroup" aria-label={t('选择头像')}>{AVATAR_PRESETS.map(item => <Button key={item.id} type="text" shape="circle" role="radio" aria-checked={current === item.id} aria-label={item.id}
        className={current === item.id ? 'is-on' : ''} icon={<item.Icon size={20} />} onClick={() => { setPicking(false); void save({ avatar: 'preset:' + item.id }); }} />)}</div>
      <Button type="text" icon={<Image />} onClick={() => input.current?.click()}>{problem ? t('重新选择') : t('上传图片')}</Button>
      {problem && <span className="pa-error" role="alert">{problem}</span>}
      <input ref={input} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={event => void upload(event.target.files?.[0])} />
    </div>}>
      <button type="button" className="pa-bare" aria-label={t('更换头像')}><PersonalAvatar avatar={agent.config.avatar} name={name} size={40} /></button>
    </Popover>
    {draft === undefined ? <><h1>{name}</h1><IconButton label={t('重命名')} icon={<Pencil />} onClick={() => setDraft(name)} /></>
      : <Input autoFocus aria-label={t('智能体名称')} value={draft} maxLength={MAX_NAME_LENGTH} showCount placeholder={DEFAULT_AGENT_NAME}
        onChange={event => setDraft(event.target.value)} onBlur={() => void rename()} onPressEnter={() => void rename()} onKeyDown={event => { if (event.key === 'Escape') setDraft(undefined); }} />}
  </div>;
}

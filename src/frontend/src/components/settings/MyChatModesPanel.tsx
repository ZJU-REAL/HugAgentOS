import { useCallback, useEffect, useState } from 'react';
import { Button, Form, Input, Switch, message } from 'antd';
import { Pencil, Trash2 } from 'lucide-react';
import {
  apiRequest, createMyChatMode, deleteMyChatMode, listMyChatModes, unwrapData, updateMyChatMode, type ChatModeDetail,
} from '../../api';
import { t } from '../../i18n';
import { useChatModeStore } from '../../stores';
import { ChatModeCapabilityFields } from '../common/ChatModeFormFields';
import { chatModeEffortLabel, useChatModeCapabilities, type ChatModeCapabilityOptions } from '../common/chatModeForm';
import { Blank, IconButton, Page, confirmDanger } from '../ui';
import { CHAT_MODE_DEFAULTS } from '../../constants/chat';

const loadCapabilities = async () => (unwrapData<ChatModeCapabilityOptions | null>(await apiRequest<unknown>('/v1/chat-modes/options/mine')) ?? {}) as ChatModeCapabilityOptions;

/** 没写说明时，用思考强度和能用的能力概括这个模式 */
function summary(mode: ChatModeDetail): string {
  if (mode.description) return mode.description;
  const counts: Array<[number, string]> = [
    [mode.skill_ids.length, t('{n} 个技能', { n: mode.skill_ids.length })],
    [mode.mcp_server_ids.length, t('{n} 个连接器', { n: mode.mcp_server_ids.length })],
    [mode.plugin_ids.length, t('{n} 个插件', { n: mode.plugin_ids.length })],
  ];
  const scope = mode.tool_scope === 'all' ? [t('全部能力')] : counts.filter(([count]) => count > 0).map(([, text]) => text);
  return [t('思考强度{level}', { level: chatModeEffortLabel(mode.default_effort) }), ...scope].join(t('，'));
}

function ModeForm({ mode, onSaved, onCancel, onDelete }: {
  mode: ChatModeDetail | null; onSaved: () => Promise<void>; onCancel: () => void; onDelete?: () => void;
}) {
  const [form] = Form.useForm();
  const [saving, setSaving] = useState(false);
  const capabilities = useChatModeCapabilities(loadCapabilities, []);
  const save = async (values: Partial<ChatModeDetail>) => {
    setSaving(true);
    try {
      if (mode) await updateMyChatMode(mode.id, values);
      else await createMyChatMode({ ...values, enabled: true });
      await onSaved();
    } catch (error) {
      message.error(t('保存失败：{msg}', { msg: (error as Error).message }));
    } finally {
      setSaving(false);
    }
  };
  return <Form form={form} className="jx-setCard" initialValues={mode ?? { ...CHAT_MODE_DEFAULTS, tool_scope: 'all', default_effort: 'medium' }}
    onFinish={values => void save(values)}>
    <div className="jx-modeNames">
      <Form.Item name="name" rules={[{ required: true, whitespace: true, message: t('请填写名称') }]}><Input autoFocus placeholder={t('名称')} aria-label={t('名称')} maxLength={100} /></Form.Item>
      <Form.Item name="description"><Input placeholder={t('说明（选填）')} aria-label={t('说明')} maxLength={500} /></Form.Item>
    </div>
    <Form.Item name="prompt_text" noStyle><Input.TextArea autoSize={{ minRows: 4, maxRows: 14 }} placeholder={t('提示词（选填）')} aria-label={t('提示词')} /></Form.Item>
    <ChatModeCapabilityFields capabilities={capabilities} />
    <div className="jx-setInline">
      <Button type="primary" htmlType="submit" loading={saving}>{mode ? t('保存') : t('创建')}</Button>
      <Button type="text" disabled={saving} onClick={onCancel}>{t('取消')}</Button>
      {onDelete && <Button type="text" className="jx-setPushEnd" disabled={saving} onClick={onDelete}>{t('删除')}</Button>}
    </div>
  </Form>;
}

/** 设置里的「模式选择」：自己建的模式，只有自己能看见和使用。 */
export function MyChatModesPanel() {
  const [modes, setModes] = useState<ChatModeDetail[]>();
  const [failed, setFailed] = useState(false);
  /** 正在编辑的模式；'new' 是新建 */
  const [editing, setEditing] = useState<string | number | null>(null);
  const refreshModes = useChatModeStore(s => s.fetchModes);

  const load = useCallback(() => listMyChatModes()
    .then(next => { setModes(next); setFailed(false); })
    .catch(() => setFailed(true)), []);
  useEffect(() => { void load(); }, [load]);
  // 对话框上方的模式菜单同时更新，不用刷新页面
  const reload = async () => { await Promise.all([load(), refreshModes(true)]); };
  const saved = async () => { setEditing(null); await reload(); };

  const toggle = async (mode: ChatModeDetail, enabled: boolean) => {
    setModes(previous => previous?.map(item => item.id === mode.id ? { ...item, enabled } : item));
    try {
      await updateMyChatMode(mode.id, { enabled });
    } catch (error) {
      message.error(t('保存失败：{msg}', { msg: (error as Error).message }));
    }
    await reload();
  };
  const remove = (mode: ChatModeDetail) => confirmDanger({
    title: t('删除“{name}”？', { name: mode.name }), content: t('使用该模式的对话将切换为标准模式。'),
    onOk: async () => {
      try {
        await deleteMyChatMode(mode.id);
        await saved();
      } catch (error) {
        message.error(t('删除失败：{msg}', { msg: (error as Error).message }));
      }
    },
  });

  const empty = modes?.length === 0;
  return <Page title={t('模式选择')} width="set" actions={!empty && <Button type={editing === null ? 'primary' : 'default'} disabled={editing === 'new'}
    onClick={() => setEditing('new')}>{t('新建模式')}</Button>}>
    {failed && <Blank error inline title={t('模式加载失败')} onRetry={() => void load()} />}
    {empty && editing === null && <div><Button type="primary" onClick={() => setEditing('new')}>{t('新建模式')}</Button></div>}
    {editing === 'new' && <ModeForm mode={null} onSaved={saved} onCancel={() => setEditing(null)} />}
    {modes && modes.length > 0 && <ul className="jx-setList jx-modeList">
      {modes.map(mode => editing === mode.id
        ? <li key={mode.id} className="is-open"><ModeForm mode={mode} onSaved={saved} onCancel={() => setEditing(null)} onDelete={() => remove(mode)} /></li>
        : <li key={mode.id} className={mode.enabled ? 'jx-revealHost' : 'jx-revealHost is-off'}>
          <Switch size="small" checked={mode.enabled} aria-label={t('启用 {name}', { name: mode.name })} onChange={enabled => void toggle(mode, enabled)} />
          <span className="jx-modeName" title={mode.name}>{mode.name}</span>
          <span className="jx-modeSummary" title={summary(mode)}>{summary(mode)}</span>
          <span className="jx-setActions jx-revealSwap">
            <IconButton label={t('编辑')} icon={<Pencil />} onClick={() => setEditing(mode.id)} />
            <IconButton label={t('删除')} icon={<Trash2 />} onClick={() => remove(mode)} />
          </span>
        </li>)}
    </ul>}
  </Page>;
}

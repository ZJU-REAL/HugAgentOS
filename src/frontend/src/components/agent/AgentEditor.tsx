import { useEffect, useState } from 'react';
import { Button, Form, Input, InputNumber, Select, Switch, message } from 'antd';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { useEditionAgentPolicy } from '../../agentEdition';
import { t } from '../../i18n';
import { useAgentStore, type UserAgentItem } from '../../stores/agentStore';
import { getOntologyBuildFailure, type OntologyBuildFailure } from '../../utils/apiError';
import { LibraryDetail, useUnsavedGuard } from '../catalog/library';
import { OntologyBuildValidationModal } from '../common/OntologyBuildValidationModal';
import { AgentAbilityPicker } from './AgentAbilityPicker';
import { AGENT_DESCRIPTION_MAX_LENGTH, AGENT_MAX_ITERS_LIMIT, DEFAULT_AGENT_MAX_ITERS } from '../../constants/catalog';

interface AgentEditorProps { /** 不传是新建 */ agent?: UserAgentItem; onSaved: (agentId: string) => void; onClose: () => void }

const initialOf = (agent?: UserAgentItem) => (agent ? {
  name: agent.name, description: agent.description, system_prompt: agent.system_prompt, welcome_message: agent.welcome_message,
  mcp_server_ids: agent.mcp_server_ids || [], skill_ids: agent.skill_ids || [], plugin_ids: agent.plugin_ids || [], ontology_tags: agent.ontology_tags || [],
  max_iters: agent.max_iters ?? DEFAULT_AGENT_MAX_ITERS, temperature: agent.temperature ?? undefined, shared_context: !!agent.extra_config?.shared_context,
} : { scope: '', max_iters: DEFAULT_AGENT_MAX_ITERS, shared_context: false, ontology_tags: [], mcp_server_ids: [], skill_ids: [], plugin_ids: [] });

/** 新建、编辑智能体，直接在详情里改。 */
export function AgentEditor({ agent, onSaved, onClose }: AgentEditorProps) {
  const { createAgent, updateAgent, fetchAgents, fetchAvailableResources } = useAgentStore();
  const policy = useEditionAgentPolicy();
  const [form] = Form.useForm();
  const name = Form.useWatch('name', form);
  const prompt = Form.useWatch('system_prompt', form);
  const [saving, setSaving] = useState(false);
  const [more, setMore] = useState(false);
  const [buildFailure, setBuildFailure] = useState<OntologyBuildFailure | null>(null);
  useEffect(() => { void fetchAvailableResources(); }, [fetchAvailableResources]);
  useUnsavedGuard(() => form.isFieldsTouched());

  const save = async () => {
    const { shared_context: sharedContext, scope, ...values } = form.getFieldsValue(true);
    const payload: Partial<UserAgentItem> = { ...values, extra_config: { ...agent?.extra_config, shared_context: !!sharedContext } };
    setSaving(true);
    try {
      const saved = agent ? await updateAgent(agent.agent_id, payload) : await createAgent({ ...payload, ...policy.scopePayload(scope) });
      message.success(agent ? t('已更新') : t('已创建'));
      await fetchAgents();
      onSaved(saved.agent_id);
    } catch (error) {
      const failure = getOntologyBuildFailure(error);
      if (failure) setBuildFailure(failure);
      else message.error((error as Error).message || (agent ? t('更新失败') : t('创建失败')));
    } finally { setSaving(false); }
  };

  return <Form form={form} component={false} layout="vertical" initialValues={initialOf(agent)} onFinish={() => void save()}>
    <LibraryDetail title={<Form.Item name="name" noStyle rules={[{ required: true, whitespace: true, message: t('请输入智能体名称') }]}><Input className="jx-libName" autoFocus={!agent} aria-label={t('名称')} placeholder={t('智能体名称')} maxLength={50} /></Form.Item>} actions={<>
      <Button type="primary" size="small" loading={saving} disabled={!name?.trim() || !prompt?.trim()} onClick={form.submit}>{agent ? t('更新') : t('创建')}</Button>
      <Button type="text" size="small" onClick={onClose}>{t('取消')}</Button>
    </>}>
      <div className="jx-libForm">
        <Form.Item name="system_prompt" label={t('做什么')} className="is-full" rules={[{ required: true, whitespace: true, message: t('请填写职责') }]}>
          <Input.TextArea maxLength={5000} autoSize={{ minRows: 9, maxRows: 24 }} placeholder={t('读这周的工单，按原因归类，找出变多的那几类')} />
        </Form.Item>
        <Form.Item label={t('可用能力')} className="is-full"><AgentAbilityPicker /></Form.Item>
        <Form.Item label={t('谁能用')} name={agent ? undefined : 'scope'}>
          {agent ? <Input readOnly value={agent.owner_type === 'user' ? t('仅自己') : policy.scopeLabel(agent)} />
            : <Select options={[{ value: '', label: t('仅自己') }, ...policy.scopes]} />}
        </Form.Item>
        <Form.Item name="welcome_message" label={t('开场白')}><Input maxLength={500} /></Form.Item>
        <div className="is-full"><Button type="text" size="small" className="jx-libMore" aria-expanded={more} icon={more ? <ChevronDown /> : <ChevronRight />} iconPlacement="end" onClick={() => setMore(!more)}>{t('更多设置')}</Button></div>
        <div className="jx-libForm is-full" hidden={!more}>
          <Form.Item name="description" label={t('简介')}><Input maxLength={AGENT_DESCRIPTION_MAX_LENGTH} /></Form.Item>
          <Form.Item name="max_iters" label={t('最多推理轮次')}><InputNumber min={1} max={AGENT_MAX_ITERS_LIMIT} style={{ width: '100%' }} /></Form.Item>
          <Form.Item name="temperature" label={t('温度')} tooltip={t('0 到 2，越低越稳定，默认 0.6')}><InputNumber min={0} max={2} step={0.1} placeholder="0.6" style={{ width: '100%' }} /></Form.Item>
          <div className="is-full jx-libLine"><Form.Item name="shared_context" valuePropName="checked" noStyle><Switch size="small" aria-label={t('被调用时读取完整对话')} /></Form.Item>{t('被调用时读取完整对话')}</div>
        </div>
      </div>
      <OntologyBuildValidationModal failure={buildFailure} onClose={() => setBuildFailure(null)} />
    </LibraryDetail>
  </Form>;
}

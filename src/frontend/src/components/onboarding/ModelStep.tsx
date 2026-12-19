import { useState } from 'react';
import { Button, Form, Input, Segmented, Select } from 'antd';
import { assignModelRole, type ModelProviderItem, type ModelRoleAssignment, type ProviderSchema, createModelProvider, type ModelProviderInput } from '../../api';
import { t } from '../../i18n';
import { ProviderTiles } from '../settings/ModelForm';

const EXTRA_LABELS: Record<ExtraModelKind, { name: string; use: string }> = {
  embedding: { name: t('索引模型'), use: t('可选，用于知识库和记忆检索') },
  reranker: { name: t('重排模型'), use: t('可选，用于优化检索结果排序') },
};
const modelOptions = (models: ModelProviderItem[]) => models.map(model => ({ value: model.provider_id, label: model.display_name }));

function ExtraModelFields({ kind, models, schemas }: { kind: ExtraModelKind; models: ModelProviderItem[]; schemas: ProviderSchema[] }) {
  const form = Form.useFormInstance<ModelValues>();
  const mode = Form.useWatch([kind, 'mode'], form);
  const fillAddress = (provider: string) => {
    const schema = schemas.find(item => item.id === provider);
    if (schema?.autofill_base_url && schema.base_url_template) form.setFieldValue([kind, 'base_url'], schema.base_url_template);
  };
  return <section className="jx-setupExtra">
    <h3>{EXTRA_LABELS[kind].name}<span>{EXTRA_LABELS[kind].use}</span></h3>
    <div className="jx-setInline">
      <Form.Item name={[kind, 'mode']} noStyle><Segmented options={[
        { value: 'none', label: t('不使用') }, { value: 'existing', label: t('选择已有'), disabled: !models.length }, { value: 'new', label: t('新增') }]} /></Form.Item>
      <Form.Item name={[kind, 'provider_id']} noStyle hidden={mode !== 'existing'}><Select aria-label={EXTRA_LABELS[kind].name} popupMatchSelectWidth={false} options={modelOptions(models)} /></Form.Item>
    </div>
    {mode === 'new' && <div className="jx-fieldGrid">
      <Form.Item name={[kind, 'provider']} label={t('厂商')}><Select onChange={fillAddress} popupMatchSelectWidth={false}
        options={schemas.filter(schema => schema.supports_types?.includes(kind) ?? true).map(schema => ({ value: schema.id, label: schema.label || schema.id }))} /></Form.Item>
      <Form.Item name={[kind, 'base_url']} label={t('地址')} rules={[{ required: true, whitespace: true, message: t('请填写模型地址') }]}><Input placeholder="https://" /></Form.Item>
      <Form.Item name={[kind, 'model_name']} label={t('模型名')} rules={[{ required: true, whitespace: true, message: t('请填写模型名') }]}><Input /></Form.Item>
      <Form.Item name={[kind, 'api_key']} label="API Key"><Input.Password autoComplete="new-password" /></Form.Item>
      <Form.Item name={[kind, 'display_name']} label={t('显示名称')}><Input placeholder={t('留空则使用模型名')} /></Form.Item>
    </div>}
  </section>;
}

/** 连上模型：平时只要选厂商、填密钥和模型名，其他的收在下面。 */
export function ModelStep({ models, roles, schemas, onSaved }: {
  models: ModelProviderItem[]; roles: ModelRoleAssignment[]; schemas: ProviderSchema[]; onSaved: () => Promise<void>;
}) {
  const [form] = Form.useForm<ModelValues>();
  const active = (type: ModelProviderItem['provider_type']) => models.filter(model => model.provider_type === type && model.is_active);
  const assigned = (role: string) => roles.find(item => item.role_key === role)?.provider_id ?? undefined;
  const chatModels = active('chat');
  const [created, setCreated] = useState<ModelProviderItem[]>([]);
  const choices = (type: ModelProviderItem['provider_type']) => [...active(type), ...created.filter(model => model.provider_type === type)];
  const [existing, setExisting] = useState(chatModels.length > 0);
  const [more, setMore] = useState(false);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState('');
  const defaultSchema = schemas.find(schema => schema.id === 'deepseek') ?? schemas[0];
  const extraDefaults = (kind: ExtraModelKind) => {
    const provider_id = assigned(kind) ?? active(kind)[0]?.provider_id;
    return { mode: provider_id ? 'existing' as const : 'none' as const, provider_id, provider: 'openai_compatible' };
  };

  const pickProvider = (id: string) => {
    const schema = schemas.find(item => item.id === id);
    const address = schema?.autofill_base_url ? schema.base_url_template : '';
    form.setFieldValue('base_url', address);
    // 没有固定地址的厂商要自己填
    if (!address) setMore(true);
  };
  const save = async (values: ModelValues) => {
    setSaving(true);
    setProblem('');
    try {
      let mainId = values.provider_id;
      if (!existing) {
        const model = await createModel('chat', values);
        mainId = model.provider_id;
        // 后面的模型没连上时，重试不会再添加一遍
        setCreated(previous => [...previous, model]);
        form.setFieldValue('provider_id', mainId);
        setExisting(true);
      }
      if (mainId) await assignMainModel(roles, mainId);
      for (const kind of ['embedding', 'reranker'] as const) {
        const extra = form.getFieldValue(kind) as ModelValues[ExtraModelKind];
        if (extra.mode === 'none') continue;
        let id = extra.provider_id;
        if (extra.mode === 'new') {
          const model = await createModel(kind, extra);
          id = model.provider_id;
          setCreated(previous => [...previous, model]);
          form.setFieldValue(kind, { ...extra, mode: 'existing', provider_id: id });
        }
        if (id) await assignModelRole(kind, id);
      }
      await onSaved();
    } catch (error) {
      setProblem((error as Error).message || t('模型连接失败，请检查地址和密钥'));
    } finally {
      setSaving(false);
    }
  };

  return <Form form={form} layout="vertical" requiredMark={false} className="jx-setupForm" onFinish={() => void save(form.getFieldsValue(true))}
    onFinishFailed={() => setMore(true)} initialValues={{
      provider: defaultSchema?.id, base_url: defaultSchema?.base_url_template, provider_id: assigned('main_agent') ?? chatModels[0]?.provider_id,
      embedding: extraDefaults('embedding'), reranker: extraDefaults('reranker'),
    }}>
    {existing
      ? <Form.Item name="provider_id" label={t('对话模型')} rules={[{ required: true, message: t('请选择一个模型') }]}><Select options={modelOptions(choices('chat'))} /></Form.Item>
      : <>
        <Form.Item name="provider" noStyle><ProviderTiles schemas={schemas.filter(schema => schema.supports_types?.includes('chat') ?? true)} onChange={pickProvider} /></Form.Item>
        <div className="jx-fieldGrid">
          <Form.Item name="api_key" label="API Key"><Input.Password autoComplete="new-password" placeholder="sk-…" /></Form.Item>
          <Form.Item name="model_name" label={t('模型')} rules={[{ required: true, whitespace: true, message: t('请填写模型名') }]}><Input placeholder="deepseek-chat" /></Form.Item>
        </div>
        <div className="jx-fieldGrid" hidden={!more}>
          <Form.Item name="base_url" label={t('接口地址')} rules={[{ required: true, whitespace: true, message: t('请填写模型地址') }]}><Input placeholder="https://" /></Form.Item>
          <Form.Item name="display_name" label={t('显示名称')}><Input placeholder={t('留空则使用模型名')} /></Form.Item>
          <Form.Item name="context_length" label={t('上下文长度')}><Input type="number" min={1024} placeholder={t('留空则自动检测')} /></Form.Item>
        </div>
      </>}
    <div className="jx-setupForm" hidden={!more}>
      <ExtraModelFields kind="embedding" models={choices('embedding')} schemas={schemas} />
      <ExtraModelFields kind="reranker" models={choices('reranker')} schemas={schemas} />
    </div>
    {problem && <span className="jx-setError" role="alert">{problem}</span>}
    <div className="jx-setInline">
      <Button type="primary" htmlType="submit" loading={saving}>{t('测试并继续')}</Button>
      {choices('chat').length > 0 && <Button type="text" disabled={saving} onClick={() => setExisting(!existing)}>{existing ? t('添加新模型') : t('选择已有模型')}</Button>}
      <Button type="text" aria-expanded={more} disabled={saving} onClick={() => setMore(!more)}>{more ? t('收起') : t('更多设置')}</Button>
    </div>
  </Form>;
}

type ExtraModelKind = 'embedding' | 'reranker';

interface NewModel { provider?: string; base_url?: string; api_key?: string; model_name?: string; display_name?: string; context_length?: number }
interface ExtraModel extends NewModel { mode: 'none' | 'existing' | 'new'; provider_id?: string }
interface ModelValues extends NewModel { provider_id?: string; embedding: ExtraModel; reranker: ExtraModel }

/** 主模型会接管所有对话角色；读图片这类要求特定能力的角色不能自动指派，否则纯文本模型会让引导失败。 */
const takesMainModel = (role: ModelRoleAssignment) => (role.required_type || role.type) === 'chat' && role.role_key !== 'vision' && !role.requires_capability;

async function createModel(type: ModelProviderInput['provider_type'], draft: NewModel): Promise<ModelProviderItem> {
  const name = draft.model_name?.trim() ?? '';
  return createModelProvider({
    display_name: draft.display_name?.trim() || name, provider_type: type, provider: draft.provider || 'openai_compatible',
    base_url: draft.base_url?.trim() ?? '', api_key: draft.api_key?.trim() ?? '', model_name: name, is_active: true,
    // 不填上下文长度时，后端保存时自己向上游查询
    ...(type === 'chat' && { extra_config: draft.context_length ? { context_length: Number(draft.context_length) } : {} }),
  });
}

async function assignMainModel(roles: ModelRoleAssignment[], providerId: string): Promise<void> {
  await Promise.all(roles.filter(takesMainModel).map(role => assignModelRole(role.role_key, providerId)));
}

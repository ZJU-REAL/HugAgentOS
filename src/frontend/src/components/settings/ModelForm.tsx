import { useState } from 'react';
import { Button, Checkbox, Form, Input, Select, Switch, message } from 'antd';
import {
  createModelProvider, detectModelContextLength, updateModelProvider, type ModelProviderInput, type ModelProviderItem, type ProviderSchema,
} from '../../api';
import { t } from '../../i18n';
import { describeContextProbe } from '../../utils/contextUsage';
import { collectReasoningFields, reasoningFormValues } from '../../utils/reasoningEffort';
import { ReasoningEffortFields } from '../common/ReasoningEffortFields';
import { BrandLogo, modelBrand } from '../ui';
import { MODEL_TYPE_LABELS } from '../../constants/models';

const COMMON_PROVIDERS = [
  ['deepseek', 'DeepSeek'], ['qwen_compat', t('通义千问')], ['moonshot', 'Kimi'], ['zhipu', t('智谱')],
  ['openai', 'OpenAI'], ['anthropic', 'Anthropic'], ['ollama', 'Ollama'],
] as const;

/** 选厂商：常用的直接点，其余在「其他」里挑。首次引导也用它。 */
export function ProviderTiles({ value, schemas, onChange }: { value?: string; schemas: ProviderSchema[]; onChange?: (provider: string) => void }) {
  const common = COMMON_PROVIDERS.filter(([id]) => schemas.some(schema => schema.id === id));
  const others = schemas.filter(schema => !COMMON_PROVIDERS.some(([id]) => id === schema.id));
  const isOther = !!value && !common.some(([id]) => id === value);
  return <div className="jx-providerTiles">
    {common.map(([id, label]) => <Button key={id} aria-pressed={id === value} className={id === value ? 'is-on' : ''} onClick={() => onChange?.(id)}>
      <BrandLogo name={modelBrand(null, id)} />{label}</Button>)}
    {others.length > 0 && <Select className={isOther ? 'is-on' : ''} value={isOther ? value : undefined} placeholder={t('其他')} aria-label={t('其他厂商')}
      popupMatchSelectWidth={false} onChange={onChange} options={others.map(schema => ({ value: schema.id, label: schema.label || schema.id }))} />}
  </div>;
}

/** 添加或修改一个模型，在原地展开。保存时后端会连一次，连不上就不保存。 */
export function ModelForm({ model, schemas, onSaved, onCancel }: {
  model: ModelProviderItem | null; schemas: ProviderSchema[]; onSaved: () => Promise<void>; onCancel: () => void;
}) {
  const [form] = Form.useForm();
  const [saving, setSaving] = useState(false);
  const [detecting, setDetecting] = useState(false);
  const [problem, setProblem] = useState('');
  const extraConfig = model?.extra_config;
  const [probeHint, setProbeHint] = useState(extraConfig?.context_length_source ? t('该值由系统自动探测，保存即确认') : '');
  const type = Form.useWatch('provider_type', form) ?? model?.provider_type ?? 'chat';

  const pickProvider = (id: string) => {
    const next = schemas.find(schema => schema.id === id);
    if (next?.autofill_base_url && next.base_url_template) form.setFieldValue('base_url', next.base_url_template);
  };
  const pickType = (value: string) => {
    const current = schemas.find(schema => schema.id === form.getFieldValue('provider'));
    if (value !== 'audio' && current?.supports_types?.includes(value)) return;
    // 原来的厂商不支持这个用途：换成兼容接口，地址也不再沿用
    form.setFieldsValue({ provider: value === 'audio' ? 'audio_compatible' : 'openai_compatible', base_url: '' });
  };
  const detect = async () => {
    const values = form.getFieldsValue();
    if (!values.model_name) { message.warning(t('请先填写模型名')); return; }
    setDetecting(true);
    try {
      const result = await detectModelContextLength({
        provider: values.provider || 'openai_compatible', provider_type: values.provider_type || 'chat', base_url: values.base_url || '',
        api_key: values.api_key || '', model_name: values.model_name, provider_id: model?.provider_id,
      });
      setProbeHint(describeContextProbe(result));
      // 只填进表单，确认后才保存
      if (result.context_length > 0) form.setFieldValue('context_length', result.context_length);
    } catch (error) {
      message.error(t('探测失败：{msg}', { msg: (error as Error).message }));
    } finally {
      setDetecting(false);
    }
  };
  const save = async () => {
    const values = form.getFieldsValue();
    const extra: Record<string, unknown> = { ...(extraConfig ?? {}) };
    const keep = (key: string, value: unknown) => { if (value) extra[key] = value; else delete extra[key]; };
    keep('context_length', values.context_length && Number(values.context_length));
    keep('supports_reasoning_effort', values.provider_type === 'chat' && !!values.supports_reasoning_effort);
    keep('supports_vision', values.provider_type === 'chat' && !!values.supports_vision);
    collectReasoningFields({ ...values, reasoning_effort_detected: form.getFieldValue('reasoning_effort_detected') }, extra, extraConfig);
    const payload: Partial<ModelProviderInput> = {
      display_name: values.display_name || values.model_name, provider: values.provider, provider_type: values.provider_type,
      base_url: values.base_url || '', model_name: values.model_name, is_active: values.is_active, extra_config: extra,
    };
    // 修改时留空表示沿用原来的密钥
    if (values.api_key) payload.api_key = values.api_key;
    setSaving(true);
    setProblem('');
    try {
      if (model) await updateModelProvider(model.provider_id, payload);
      else await createModelProvider({ api_key: '', ...payload } as ModelProviderInput);
      await onSaved();
    } catch (error) {
      setProblem((error as Error).message);
    } finally {
      setSaving(false);
    }
  };

  return <Form form={form} layout="vertical" requiredMark={false} className="jx-setCard jx-modelForm" onFinish={() => void save()} initialValues={{
    provider: model?.provider ?? 'deepseek', provider_type: model?.provider_type ?? 'chat', is_active: model?.is_active ?? true,
    base_url: model?.base_url ?? schemas.find(schema => schema.id === 'deepseek')?.base_url_template, display_name: model?.display_name, model_name: model?.model_name,
    context_length: extraConfig?.context_length, supports_reasoning_effort: !!extraConfig?.supports_reasoning_effort,
    supports_vision: !!extraConfig?.supports_vision, ...reasoningFormValues(extraConfig),
  }}>
    <Form.Item name="provider" noStyle><ProviderTiles schemas={schemas.filter(schema => schema.supports_types?.includes(type) ?? true)} onChange={pickProvider} /></Form.Item>
    <div className="jx-fieldGrid">
      <Form.Item name="api_key" label={t('API 密钥')}><Input.Password autoComplete="new-password" placeholder={model ? t('留空则保留原密钥') : 'sk-…'} /></Form.Item>
      <Form.Item name="model_name" label={t('模型')} rules={[{ required: true, whitespace: true, message: t('请填写模型名') }]}><Input placeholder={type === 'audio' ? 'Qwen3-ASR-0.6B' : 'deepseek-chat'} /></Form.Item>
      <Form.Item name="display_name" label={t('显示名称')}><Input maxLength={100} placeholder={t('留空则使用模型名')} /></Form.Item>
      <Form.Item name="provider_type" label={t('用途')}><Select onChange={pickType} options={Object.entries(MODEL_TYPE_LABELS).map(([value, label]) => ({ value, label }))} /></Form.Item>
      <Form.Item name="base_url" label={t('接口地址')}><Input placeholder="https://api.example.com/v1" /></Form.Item>
      <Form.Item label={t('上下文长度')} extra={probeHint || undefined}>
        <div className="jx-setInline"><Form.Item name="context_length" noStyle><Input type="number" placeholder="131072" /></Form.Item>
          <Button size="small" loading={detecting} onClick={() => void detect()}>{t('检测')}</Button></div>
      </Form.Item>
    </div>
    <div hidden={type !== 'chat'}>
      <div className="jx-modeLine"><span>{t('模型能力')}</span><div>
        <Form.Item name="supports_vision" valuePropName="checked" noStyle><Checkbox>{t('图片理解')}</Checkbox></Form.Item>
        <Form.Item name="supports_reasoning_effort" valuePropName="checked" noStyle><Checkbox>{t('思考强度调节')}</Checkbox></Form.Item>
      </div></div>
      {type === 'chat' && <ReasoningEffortFields providerId={model?.provider_id} />}
    </div>
    <div className="jx-modeLine"><span>{t('启用')}</span><div><Form.Item name="is_active" valuePropName="checked" noStyle><Switch size="small" /></Form.Item></div></div>
    {problem && <span className="jx-setError" role="alert">{problem}</span>}
    <div className="jx-setInline"><Button type="primary" htmlType="submit" loading={saving}>{model ? t('测试并保存') : t('测试并添加')}</Button>
      <Button type="text" disabled={saving} onClick={onCancel}>{t('取消')}</Button></div>
  </Form>;
}

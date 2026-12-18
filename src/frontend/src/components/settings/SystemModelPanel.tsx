import { useCallback, useEffect, useState } from 'react';
import { Button, Select, message } from 'antd';
import { Pencil, Power, RefreshCw, Trash2 } from 'lucide-react';
import {
  assignModelRole, deleteModelProvider, getModelProviderSchemas, listModelProviders, listModelRoles, testModelProvider, unassignModelRole,
  updateModelProvider, type ModelProviderItem, type ModelRoleAssignment, type ProviderSchema,
} from '../../api';
import { t } from '../../i18n';
import { useModelCapabilitiesStore } from '../../stores';
import { Blank, BrandLogo, IconButton, MoreMenu, Page, Row, confirmDanger, modelBrand } from '../ui';
import { ModelForm } from './ModelForm';
import { SetRow } from './SetRow';
import { MODEL_TYPE_LABELS } from '../../constants/models';

/** 这个角色能用的模型。已指派但现在不合格的也留着，否则看起来像没选。 */
function roleCandidates(role: ModelRoleAssignment, models: ModelProviderItem[]) {
  const type = role.required_type || role.type;
  return models.filter(model => model.provider_id === role.provider_id
    || ((!type || model.provider_type === type) && (!role.requires_capability || !!model.extra_config?.[role.requires_capability])));
}

function ModelUses({ models, roles, onChanged }: { models: ModelProviderItem[]; roles: ModelRoleAssignment[]; onChanged: () => Promise<void> }) {
  const { capabilities, selectedModelProviderId, setSelectedModelProviderId } = useModelCapabilitiesStore();
  const assign = async (role: string, model?: string) => {
    try {
      if (model) await assignModelRole(role, model);
      else await unassignModelRole(role);
    } catch (error) {
      message.error((error as Error).message);
    }
    await onChanged();
  };
  return <section className="jx-modelUses">
    <h2>{t('模型分配')}</h2>
    <SetRow label={t('新对话')}><Select value={selectedModelProviderId || undefined} placeholder={t('选择模型')} aria-label={t('新对话')}
      disabled={!capabilities.user_model_switch_enabled || !capabilities.user_selectable_models.length} onChange={setSelectedModelProviderId}
      options={capabilities.user_selectable_models.map(model => ({ value: model.provider_id, label: model.display_name }))} /></SetRow>
    {roles.map(role => {
      const label = t((role.label as string) || role.role_key);
      const used = models.find(model => model.provider_id === role.provider_id);
      return <SetRow key={role.role_key} label={label}><Select value={role.provider_id || undefined} placeholder={t('选择模型')} aria-label={label} allowClear
        status={used?.last_test_status === 'failed' ? 'error' : undefined} popupMatchSelectWidth={false}
        options={roleCandidates(role, models).map(model => ({ value: model.provider_id, label: model.display_name }))}
        notFoundContent={role.requires_capability ? t('暂无支持图片理解的模型') : t('暂无可用模型')}
        onChange={value => void assign(role.role_key, value)} /></SetRow>;
    })}
  </section>;
}

/** 社区版的模型设置：左边是已添加的模型，右边是它们用在哪里。 */
export function SystemModelPanel() {
  const [models, setModels] = useState<ModelProviderItem[]>([]);
  const [roles, setRoles] = useState<ModelRoleAssignment[]>([]);
  const [schemas, setSchemas] = useState<ProviderSchema[]>([]);
  const [failed, setFailed] = useState(false);
  const [editing, setEditing] = useState<ModelProviderItem | 'new' | null>(null);
  const [testing, setTesting] = useState('');

  const reload = useCallback(() => Promise.all([listModelProviders(), listModelRoles()]).then(([nextModels, nextRoles]) => {
    setModels(nextModels);
    setRoles(nextRoles);
    setFailed(false);
    void useModelCapabilitiesStore.getState().fetchCapabilities();
  }).catch(() => setFailed(true)), []);
  useEffect(() => {
    void reload();
    getModelProviderSchemas().then(setSchemas).catch(() => setSchemas([]));
  }, [reload]);

  const run = async (action: () => Promise<unknown>) => {
    try {
      await action();
    } catch (error) {
      message.error((error as Error).message);
    }
    await reload();
  };
  const test = async (model: ModelProviderItem) => {
    setTesting(model.provider_id);
    await run(async () => {
      const result = await testModelProvider(model.provider_id);
      if (result.success) message.success(t('“{name}”连接正常', { name: model.display_name }));
      else message.error(result.error || t('模型连接失败，请检查地址和密钥'));
    });
    setTesting('');
  };
  const menu = (model: ModelProviderItem) => [
    { key: 'edit', icon: <Pencil />, label: t('编辑'), onClick: () => setEditing(model) },
    { key: 'toggle', icon: <Power />, label: model.is_active ? t('停用') : t('启用'), onClick: () => void run(() => updateModelProvider(model.provider_id, { is_active: !model.is_active })) },
    { type: 'divider' as const },
    { key: 'delete', icon: <Trash2 />, label: t('删除'), onClick: () => confirmDanger({
      title: t('删除 {name}？', { name: model.display_name }), content: t('删除后需为相关功能重新选择模型。'), onOk: () => run(() => deleteModelProvider(model.provider_id)) }) },
  ];

  if (editing) {
    return <Page title={t('模型')} width="set"><ModelForm key={editing === 'new' ? 'new' : editing.provider_id} model={editing === 'new' ? null : editing} schemas={schemas}
      onCancel={() => setEditing(null)} onSaved={async () => { setEditing(null); await reload(); }} /></Page>;
  }
  const broken = (model: ModelProviderItem) => model.is_active && model.last_test_status === 'failed';
  const ordered = [...models].sort((a, b) => Number(broken(b)) - Number(broken(a)) || Number(b.is_active) - Number(a.is_active));
  return <Page title={t('模型')} actions={<><IconButton label={t('刷新')} icon={<RefreshCw />} onClick={() => void reload()} />
    <Button type="primary" onClick={() => setEditing('new')}>{t('添加模型')}</Button></>}>
    {failed && <Blank error inline title={t('模型加载失败')} onRetry={() => void reload()} />}
    <div className="jx-modelColumns">
      <section className="jx-modelAdded"><h2>{t('已添加')}</h2>
        {ordered.map(model => <Row key={model.provider_id} muted={!model.is_active} icon={<BrandLogo name={modelBrand(model.model_name, model.provider)} />}
          title={<span title={model.model_name}>{model.display_name}<small>{MODEL_TYPE_LABELS[model.provider_type] || model.provider_type}</small></span>}
          end={broken(model) ? <span className="jx-setError">{t('连接失败')}</span> : !model.is_active ? t('已停用') : !model.last_test_status && t('未测试')}
          actions={<><Button size="small" loading={testing === model.provider_id} onClick={() => broken(model) ? setEditing(model) : void test(model)}>
            {broken(model) ? t('修改') : t('测试')}</Button><MoreMenu items={menu(model)} /></>} />)}
      </section>
      <ModelUses models={models} roles={roles} onChanged={reload} />
    </div>
  </Page>;
}

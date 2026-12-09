import { useCallback, useEffect, useMemo, useState } from 'react';
import { Form, message } from 'antd';
import { createMySkill, getMySkill, getOntologyTagOptions, type MySkillFileInfo } from '../../api';
import { t } from '../../i18n';
import { useAgentStore, useCatalogStore } from '../../stores';
import type { OntologyTagOption } from '../../types';
import { getOntologyBuildFailure, type OntologyBuildFailure } from '../../utils/apiError';

const isOntologyTag = (tag: string) => tag.startsWith('ontology:');
/** 技能 ID 只能用小写字母和数字，中文名推不出来，先给一个不会重的。 */
const newSkillId = () => `skill-${Date.now().toString(36)}`;

/** 新建或编辑一个技能的表单；skillId 为空是新建。 */
export function useSkillEditor(skillId: string | null, onSaved: (id: string) => void) {
  const fetchCatalog = useCatalogStore(state => state.fetchCatalog);
  const availableResources = useAgentStore(state => state.availableResources);
  const fetchAvailableResources = useAgentStore(state => state.fetchAvailableResources);
  const [form] = Form.useForm();
  const [icon, setIcon] = useState('');
  const [revision, setRevision] = useState<string | undefined>();
  const [files, setFiles] = useState<MySkillFileInfo[]>([]);
  const [loading, setLoading] = useState(!!skillId);
  const [loadError, setLoadError] = useState('');
  const [saving, setSaving] = useState(false);
  const [buildFailure, setBuildFailure] = useState<OntologyBuildFailure | null>(null);
  const [ontologyTagOptions, setOntologyTagOptions] = useState<OntologyTagOption[]>([]);

  useEffect(() => {
    void fetchAvailableResources();
    let cancelled = false;
    void getOntologyTagOptions('skill').then(items => { if (!cancelled) setOntologyTagOptions(items); }).catch(() => undefined);
    return () => { cancelled = true; };
  }, [fetchAvailableResources]);

  const load = useCallback(async () => {
    if (!skillId) {
      form.setFieldsValue({ name: newSkillId(), tags: [], ontology_tags: [], mcp_server_ids: [] });
      return;
    }
    setLoading(true);
    setLoadError('');
    try {
      const detail = await getMySkill(skillId);
      setRevision((detail as typeof detail & { revision?: string }).revision);
      setIcon(detail.icon || '');
      setFiles(detail.extra_files || []);
      form.setFieldsValue({
        name: detail.id, display_name: detail.display_name, description: detail.description, instructions: detail.instructions, mcp_server_ids: detail.mcp_server_ids || [],
        tags: (detail.tags || []).filter(tag => !isOntologyTag(tag)), ontology_tags: (detail.tags || []).filter(isOntologyTag),
      });
    } catch (error) { setLoadError((error as Error).message || t('加载技能失败')); }
    finally { setLoading(false); }
  }, [form, skillId]);
  useEffect(() => { void load(); }, [load]);

  const refreshFiles = useCallback(async () => {
    // 刷新失败就保留现在的清单
    if (skillId) await getMySkill(skillId).then(detail => setFiles(detail.extra_files || [])).catch(() => undefined);
  }, [skillId]);

  const connectorOptions = useMemo(
    () => (availableResources?.mcp_servers || []).map(server => ({ value: server.id, label: server.enabled ? server.name : `${server.name}${t('（未启用）')}` })),
    [availableResources?.mcp_servers],
  );

  const save = async () => {
    const values = form.getFieldsValue(true);
    setSaving(true);
    try {
      const input = {
        name: values.name, display_name: values.display_name, description: (values.description || '').trim(), instructions: values.instructions, icon, expected_revision: revision,
        tags: [...new Set([...(values.tags || []).filter((tag: string) => !isOntologyTag(tag)), ...(values.ontology_tags || [])])], mcp_server_ids: values.mcp_server_ids || [],
      };
      await createMySkill(input);
      message.success(skillId ? t('技能已更新') : t('技能已创建'));
      await fetchCatalog();
      onSaved(values.name);
    } catch (error) {
      const failure = getOntologyBuildFailure(error);
      if (failure) setBuildFailure(failure);
      else message.error((error as Error).message || (skillId ? t('更新失败') : t('创建失败')));
    } finally { setSaving(false); }
  };

  return { form, icon, setIcon, files, refreshFiles, loading, loadError, load, saving, save, buildFailure, setBuildFailure, ontologyTagOptions, connectorOptions };
}

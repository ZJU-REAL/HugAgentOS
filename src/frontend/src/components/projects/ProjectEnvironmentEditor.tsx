import { useEffect, useState } from 'react';
import { Segmented } from 'antd';
import type { EnvironmentField, ProjectEnvironment } from '../../api/projectEnvironment';
import { useAuthStore } from '../../stores';
import { canInstallFromMarket } from '../../utils/marketPermission';
import { SkeletonLines } from '../common/LoadState';
import { Blank } from '../ui';
import { visibleEnvironmentDependencies } from './environmentDependencyDisplay';
import ProjectEnvironmentMarkets from './ProjectEnvironmentMarkets';
import ProjectEnvironmentResourcePicker from './ProjectEnvironmentResourcePicker';
import { useProjectEnvironment } from './useProjectEnvironment';
import { t } from '../../i18n';

const fields: EnvironmentField[] = ['agent_ids', 'skill_ids', 'mcp_ids', 'plugin_ids'];

export default function ProjectEnvironmentEditor({ value, onChange, projectId, onReadyChange, hideMode, disabled }: {
  value: ProjectEnvironment;
  onChange: (value: ProjectEnvironment) => void;
  projectId?: string;
  onReadyChange?: (ready: boolean) => void;
  /** 外面已经有「全部 / 手动选择」的选择 */
  hideMode?: boolean;
  disabled?: boolean;
}) {
  const [market, setMarket] = useState<EnvironmentField | null>(null);
  const authUser = useAuthStore(s => s.authUser);
  const { options, loading, error, preview, previewError, ready, load, installed, retryPreview } = useProjectEnvironment(value, onChange, projectId);
  const dependencies = visibleEnvironmentDependencies(value, options, preview);
  useEffect(() => { onReadyChange?.(ready); }, [ready, onReadyChange]);
  return <div className="jx-projectEnvironment">
    {!hideMode && <Segmented<ProjectEnvironment['mode']> value={value.mode} disabled={disabled} onChange={mode => onChange({ ...value, mode })}
      options={[{ value: 'all', label: t('全部能力') }, { value: 'custom', label: t('手动选择') }]} />}
    {value.mode === 'custom' && <>
      {error && <Blank error title={t('能力列表加载失败')} detail={error} onRetry={() => void load()} />}
      {previewError && <Blank error title={t('依赖检查未完成，暂时无法保存')} detail={previewError} onRetry={retryPreview} />}
      {loading && !options ? <SkeletonLines rows={6} /> : fields.map(field => <ProjectEnvironmentResourcePicker key={field} field={field} disabled={disabled}
        value={value[field]} options={options?.[field]} dependencies={dependencies} unavailable={preview?.unavailable}
        onChange={ids => onChange({ ...value, [field]: ids })}
        onMarket={canInstallFromMarket(authUser, field) ? () => setMarket(field) : undefined} />)}
    </>}
    <ProjectEnvironmentMarkets kind={market} onClose={() => setMarket(null)} onInstalled={(field, id) => { void installed(field, id); }} />
  </div>;
}

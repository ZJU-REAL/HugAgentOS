import { useState } from 'react';
import { Button } from 'antd';
import { t } from '../../i18n';
import { useAuthStore } from '../../stores/authStore';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { useSidebarLayoutStore } from '../../stores/sidebarLayoutStore';
import { applySidebarLayout, type SidebarLayout } from '../../utils/sidebarLayout';
import { PreviewChoices, type PreviewChoice } from './PreviewChoices';

/** 侧边栏排布：选了另一种才出现一行确认，确认后刷新页面或重启客户端。 */
export function SidebarLayoutSetting() {
  const applied = useSidebarLayoutStore(s => s.layout);
  const userId = useAuthStore(s => s.authUser?.user_id);
  const isDesktop = useDeploymentModeStore(s => s.isDesktop);
  const [selected, setSelected] = useState(applied);
  const [state, setState] = useState<'idle' | 'applying' | 'failed'>('idle');
  const choices: PreviewChoice<SidebarLayout>[] = [
    { value: 'classic', label: t('经典'), preview: <span className="jx-previewPane jx-previewPane--page">
      <span className="jx-previewNav jx-previewNav--wide"><i /><i /><i /><i /><i /><i /></span><span className="jx-previewBody"><i /><i /></span></span> },
    { value: 'modern', label: t('现代'), preview: <span className="jx-previewPane jx-previewPane--page">
      <span className="jx-previewRail"><i /><i /><i /><i /></span><span className="jx-previewNav"><i /><i /><i /></span>
      <span className="jx-previewBody"><i /><i /></span></span> },
  ];
  const apply = async () => {
    if (!userId) return;
    setState('applying');
    try {
      await applySidebarLayout(userId, selected);
    } catch {
      setState('failed');
    }
  };
  const consequence = isDesktop
    ? (selected === 'classic' ? t('将重启客户端并切换为经典侧边栏，本机运行的任务会中断') : t('将重启客户端并切换为现代侧边栏，本机运行的任务会中断'))
    : (selected === 'classic' ? t('将刷新页面并切换为经典侧边栏，未保存的编辑会丢失') : t('将刷新页面并切换为现代侧边栏，未保存的编辑会丢失'));
  return <>
    <PreviewChoices name="sidebar-layout" legend={t('侧边栏排布')} value={selected} choices={choices} disabled={state === 'applying'}
      onChange={value => { setSelected(value); setState('idle'); }} />
    {selected !== applied && <div className="jx-setInline" role="status">
      {state === 'failed'
        ? <><span className="jx-setError">{t('侧边栏设置保存失败，请检查网络')}</span><Button size="small" onClick={() => void apply()}>{t('重试')}</Button></>
        : <><span>{consequence}</span>
          <Button type="primary" size="small" loading={state === 'applying'} onClick={() => void apply()}>{isDesktop ? t('重启') : t('刷新')}</Button>
          <Button type="text" size="small" disabled={state === 'applying'} onClick={() => setSelected(applied)}>{t('取消')}</Button></>}
    </div>}
  </>;
}

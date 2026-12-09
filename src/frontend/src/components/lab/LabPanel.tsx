import type { ReactNode } from 'react';
import { Button } from 'antd';
import { Plus } from 'lucide-react';
import { usePanelHeader } from '../../hooks/usePageConfig';
import { t } from '../../i18n';
import { SkillDistillList, SkillDistillPanel } from '../../labEdition';
import { navigateTo, pathForPanel } from '../../routing/navigation';
import { useRouteSubs } from '../../routing/usePanel';
import { useAuthStore } from '../../stores';
import LoopPanel, { LoopList } from '../loop/LoopPanel';
import { Blank, Page } from '../ui';
import '../../styles/lab.css';

/** Addresses: /lab, /lab/skill-distill/<job>, /lab/autonomous-loop/<loop>; `new` starts one. */
export default function LabPanel() {
  const [section, id] = useRouteSubs();
  const enabled = useAuthStore(s => s.authUser?.lab_enabled) !== false;
  const { title } = usePanelHeader('lab', { title: t('实验室') });
  const open = (target: string) => (item?: string) => navigateTo(item ? pathForPanel('lab', target, item) : pathForPanel('lab', target));
  const openSkill = open('skill-distill'), openLoop = open('autonomous-loop');
  const back = () => navigateTo(pathForPanel('lab'));
  if (!enabled) return <Page title={title}><Blank title={t('暂无实验室权限，请联系管理员开通')} /></Page>;
  if (section === 'skill-distill') return <SkillDistillPanel selectedId={id} onSelect={openSkill} onBack={back} />;
  if (section === 'autonomous-loop') return <LoopPanel selectedId={id} onSelect={openLoop} onBack={back} />;
  return <Page title={title}><div className="jx-lab">
    {SkillDistillList && <LabSection title={t('技能蒸馏')} action={t('新建')} onNew={() => openSkill('new')}><SkillDistillList onSelect={openSkill} /></LabSection>}
    <LabSection title={t('自主循环')} action={t('新建任务')} onNew={() => openLoop('new')}><LoopList onSelect={openLoop} /></LabSection>
  </div></Page>;
}

function LabSection({ title, action, onNew, children }: { title: string; action: string; onNew: () => void; children: ReactNode }) {
  return <section aria-label={title}>
    <header><h2>{title}</h2><Button size="small" icon={<Plus />} onClick={onNew}>{action}</Button></header>
    {children}
  </section>;
}

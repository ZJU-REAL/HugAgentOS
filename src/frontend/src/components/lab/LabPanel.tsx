import { Repeat, Sparkles, LockKeyhole } from 'lucide-react';
import { usePanelHeader } from '../../hooks/usePageConfig';
import { t } from '../../i18n';
import { hasSkillDistill, SkillDistillPanel } from '../../labEdition';
import { navigateTo, pathForPanel } from '../../routing/navigation';
import { useRouteSubs } from '../../routing/usePanel';
import { useAuthStore } from '../../stores';
import LoopPanel from '../loop/LoopPanel';
import { Blank, Page, Tile, TileGrid } from '../ui';
import '../../styles/lab.css';

/** Addresses: /lab, /lab/skill-distill/<job>, /lab/autonomous-loop/<loop>; `new` starts one. */
export default function LabPanel() {
  const [section, id] = useRouteSubs();
  const enabled = useAuthStore(s => s.authUser?.lab_enabled) !== false;
  const { title } = usePanelHeader('lab', { title: t('实验室') });
  const open = (target: string) => (item?: string) => navigateTo(item ? pathForPanel('lab', target, item) : pathForPanel('lab', target));
  const openSkill = open('skill-distill'), openLoop = open('autonomous-loop');
  const back = () => navigateTo(pathForPanel('lab'));
  if (!enabled) return <Page title={title}><Blank icon={<LockKeyhole />} title={t('暂无实验室权限，请联系管理员开通')} /></Page>;
  if (section === 'skill-distill') return <SkillDistillPanel selectedId={id} onSelect={openSkill} onBack={back} />;
  if (section === 'autonomous-loop') return <LoopPanel selectedId={id} onSelect={openLoop} onBack={back} />;
  return <Page title={title}><TileGrid className="jx-lab">
    {hasSkillDistill && <Tile icon={<Sparkles />} title={t('技能蒸馏')} description={t('从选定的对话里提炼做法，生成可复用的技能')} onClick={() => openSkill()} />}
    <Tile icon={<Repeat />} title={t('自主循环')} description={t('设定目标和达标标准，智能体反复执行直到达标')} onClick={() => openLoop()} />
  </TileGrid></Page>;
}

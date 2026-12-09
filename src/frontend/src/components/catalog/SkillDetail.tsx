import { useCallback, type ReactNode } from 'react';
import { Button, type MenuProps } from 'antd';
import { getMySkill } from '../../api';
import { t } from '../../i18n';
import type { SkillItem } from '../../types';
import { stripMarkdown } from '../../utils/markdown';
import { CapabilityComposer } from './CapabilityComposer';
import { LibraryDetail, LibraryFacts, LibraryProse, useMarketDetail } from './library';
import { SkillAvatar } from './skillIcons';

interface SkillDetailProps { skill: SkillItem; menu: MenuProps['items']; source?: string; onEdit?: () => void; /** 要处理的事、申请上架 */ children?: ReactNode }

export function SkillDetail({ skill, menu, source, onEdit, children }: SkillDetailProps) {
  const mine = skill.owner === 'self';
  // 自己的技能能看到正文和文件；读不到就只显示目录里的介绍
  const load = useCallback(async (id: string) => (mine ? getMySkill(id).catch(() => null) : null), [mine]);
  const { data } = useMarketDetail(skill.id, load);
  const body = data?.instructions || skill.detail;
  return <LibraryDetail icon={<SkillAvatar icon={skill.icon} name={skill.name} size={24} />} title={skill.name} menu={menu}
    actions={onEdit && <Button size="small" onClick={onEdit}>{t('编辑')}</Button>}
    footer={skill.enabled && <CapabilityComposer key={skill.id} placeholder={t('输入任务，使用“{name}”', { name: skill.name })} use={{ activeSkill: { id: skill.id, name: skill.name } }} />}>
    {children}
    {(mine || !body) && skill.desc && <div>{stripMarkdown(skill.desc)}</div>}
    <LibraryProse markdown={body} />
    <LibraryFacts items={[
      { label: t('文件'), value: data?.extra_files?.map(file => file.filename).join(t('、')) },
      { label: t('标签'), value: skill.tags?.filter(tag => !tag.startsWith('ontology:')).join(t('、')) },
      { label: t('来源'), value: source },
      { label: t('版本'), value: skill.version && `v${skill.version.replace(/^v/i, '')}` },
    ]} />
  </LibraryDetail>;
}

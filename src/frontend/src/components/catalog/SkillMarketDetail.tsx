import { Button } from 'antd';
import { t } from '../../i18n';
import type { MarketplaceFetchers, MarketplaceSkill } from '../../types';
import { stripMarkdown } from '../../utils/markdown';
import { CredentialsCard, DetailError, LibraryDetail, LibraryFacts, LibraryProse, useMarketDetail } from './library';
import { SkillAvatar } from './skillIcons';

interface DetailProps {
  skill: MarketplaceSkill; load: MarketplaceFetchers['loadDetail']; scopeLabel?: string; installText?: string; relist?: React.ReactNode; busy: boolean; asking: boolean; open?: () => void;
  menu: React.ComponentProps<typeof LibraryDetail>['menu']; controls: (reload: () => Promise<void>) => React.ReactNode;
  onStart: () => void; onSubmit: (secrets: Record<string, string>) => void; onCancel: () => void;
}

export function SkillMarketDetail({ skill, load, scopeLabel, installText = t('安装'), relist, busy, asking, open, menu, controls, onStart, onSubmit, onCancel }: DetailProps) {
  const { data, error, reload } = useMarketDetail(skill.slug, load);
  const secrets = skill.required_secrets || [];
  return <LibraryDetail icon={<SkillAvatar icon={skill.icon_url} name={skill.display_name} size={24} />} title={skill.display_name} menu={menu}
    actions={<>
      {relist || (skill.installed ? open && <Button size="small" onClick={open}>{t('打开')}</Button>
        : !asking && <Button type="primary" size="small" loading={busy} onClick={onStart}>{installText}</Button>)}
    </>}>
    {asking && <CredentialsCard title={t('填了{name}才能用', { name: secrets.length === 1 ? secrets[0].label || secrets[0].key : t('凭据') })} busy={busy} onSubmit={onSubmit} onCancel={onCancel}
      fields={secrets.map(field => ({ key: field.key, label: field.label, required: field.required, placeholder: field.placeholder, help: field.help }))} />}
    {skill.dep_status === 'rejected' && <div>{skill.dep_reason ? t('管理员没有通过它的依赖：{reason}', { reason: skill.dep_reason }) : t('管理员没有通过它的依赖，暂时用不了')}</div>}
    <DetailError reason={error} onRetry={() => void reload()} />
    {skill.summary && <div>{stripMarkdown(skill.summary)}</div>}
    {controls(reload)}
    <LibraryProse markdown={data?.instructions} />
    <LibraryFacts items={[
      { label: t('需要'), value: secrets.map(field => field.label || field.key).join(t('、')) },
      { label: t('文件'), value: data?.files?.map(file => file.path).join(t('、')) },
      { label: t('分类'), value: skill.category },
      { label: t('标签'), value: skill.tags?.join(t('、')) },
      { label: t('作者'), value: skill.author },
      { label: t('安装后'), value: skill.installed ? undefined : scopeLabel },
      { label: t('版本'), value: skill.version && `v${skill.version.replace(/^v/i, '')}` },
    ]} />
  </LibraryDetail>;
}

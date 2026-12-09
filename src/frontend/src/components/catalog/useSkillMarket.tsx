import { useCallback, useState } from 'react';
import { message } from 'antd';
import { t } from '../../i18n';
import type { MarketplaceFetchers, MarketplaceSkill } from '../../types';
import { useMarketItems, type MarketSource } from './library';
import { useMarketAdmin } from './library/useMarketAdmin';
import { SkillAvatar } from './skillIcons';
import { SkillMarketDetail } from './SkillMarketDetail';

export interface SkillMarketOptions {
  active: boolean;
  fetchers: MarketplaceFetchers;
  onInstalled?: (result: { id: string; action?: string }, skill: MarketplaceSkill) => void;
  /** 装好以后谁能用，例如「仅自己」 */
  scopeLabel?: string;
  /** 安装按钮的文字，例如后台的「安装给全员」 */
  installText?: string;
  /** 已安装的条目怎么打开；返回 undefined 表示这里打不开 */
  open?: (skill: MarketplaceSkill) => (() => void) | undefined;
}

const depNote = (skill: MarketplaceSkill) => (skill.dep_status === 'installing' ? t('依赖安装中') : skill.dep_status === 'rejected' ? t('管理员没有通过') : undefined);

/** 技能市场的数据和详情。 */
export function useSkillMarket({ active, fetchers, onInstalled, scopeLabel, installText, open }: SkillMarketOptions): MarketSource {
  const load = useCallback(async () => {
    // 没装的在前，系统自带的最后；只在加载时排一次，刚装好的不会从眼前跳走
    const rank = (skill: MarketplaceSkill) => (skill.builtin ? 2 : skill.installed ? 1 : 0);
    return [...((await fetchers.loadList()).items || [])].sort((a, b) => rank(a) - rank(b));
  }, [fetchers]);
  const { items, setItems, loading, error, reload } = useMarketItems(active, load, t('技能市场没有加载出来'));
  const [busy, setBusy] = useState('');
  const [asking, setAsking] = useState('');
  const admin = useMarketAdmin({ kind: 'skill', fetchers, items, setItems, nameOf: skill => skill.display_name, iconOf: skill => <SkillAvatar icon={skill.icon_url} name={skill.display_name} size={18} />, reload });

  const install = async (skill: MarketplaceSkill, secrets: Record<string, string>) => {
    setBusy(skill.slug);
    try {
      const result = await fetchers.install(skill.slug, secrets);
      const pending = (result as { dep_pending?: boolean }).dep_pending;
      message.success(pending ? t('“{name}”装好了，等管理员装完依赖就能用', { name: skill.display_name })
        : result.action === 'updated' ? t('“{name}”已更新', { name: skill.display_name }) : t('“{name}”已安装', { name: skill.display_name }));
      setItems(current => current.map(item => (item.slug === skill.slug ? { ...item, installed: true, dep_status: pending ? 'installing' : 'ready' } : item)));
      setAsking('');
      onInstalled?.(result, skill);
    } catch (reason) { message.error((reason as Error).message || t('安装失败')); }
    finally { setBusy(''); }
  };
  const start = (skill: MarketplaceSkill) => { if (skill.required_secrets?.length) setAsking(skill.slug); else void install(skill, {}); };

  return {
    loading, error, reload, batch: admin.batch,
    entries: items.map(skill => ({
      id: skill.slug, name: skill.display_name, category: skill.category, keywords: `${skill.summary} ${(skill.tags || []).join(' ')} ${skill.author}`,
      icon: <SkillAvatar icon={skill.icon_url} name={skill.display_name} size={18} />,
      note: depNote(skill) ?? admin.note(skill), error: skill.dep_status === 'rejected', menu: admin.menu(skill),
      installed: skill.installed, installing: busy === skill.slug, install: () => start(skill),
    })),
    detail: slug => {
      const skill = items.find(item => item.slug === slug);
      if (!skill) return null;
      return <SkillMarketDetail key={slug} skill={skill} load={fetchers.loadDetail} scopeLabel={scopeLabel} busy={busy === slug} asking={asking === slug} open={skill.installed ? open?.(skill) : undefined}
        menu={admin.menu(skill)} installText={installText} relist={admin.relist(skill)} controls={reloadDetail => admin.controls(skill, reloadDetail)}
        onStart={() => start(skill)} onSubmit={secrets => void install(skill, secrets)} onCancel={() => setAsking('')} />;
    },
  };
}

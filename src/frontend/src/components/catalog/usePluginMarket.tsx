import { useState } from 'react';
import { Button, message } from 'antd';
import { installPlugin, listPlugins } from '../../api';
import { t } from '../../i18n';
import type { PluginInstallResult, PluginListItem } from '../../types';
import { stripMarkdown } from '../../utils/markdown';
import { CredentialsCard, LibraryDetail, LibraryFacts, useMarketItems, type MarketSource } from './library';
import { PluginAvatar } from './PluginIconPicker';

export interface PluginMarketOptions {
  active: boolean;
  onInstalled?: (result: PluginInstallResult, plugin: PluginListItem) => void;
  scopeLabel?: string;
  /** 不显示的插件 */
  excludedSlugs?: string[];
  open?: (plugin: PluginListItem) => (() => void) | undefined;
}

const secretsOf = (plugin: PluginListItem) => (plugin.required_secrets || []).map(field => (typeof field === 'string' ? { key: field, label: field, required: true } : field));

/** 插件市场的数据和详情。 */
export function usePluginMarket({ active, onInstalled, scopeLabel, excludedSlugs, open }: PluginMarketOptions): MarketSource {
  const { items, setItems, loading, error, reload } = useMarketItems(active, listPlugins, t('插件市场没有加载出来'));
  const [busy, setBusy] = useState('');
  const [asking, setAsking] = useState('');

  const install = async (plugin: PluginListItem, secrets: Record<string, string>) => {
    setBusy(plugin.slug);
    try {
      const result = await installPlugin(plugin.slug, secrets);
      setItems(current => current.map(item => (item.slug === plugin.slug ? { ...item, installed: true } : item)));
      setAsking('');
      message.success(t('“{name}”已安装', { name: plugin.name }));
      onInstalled?.(result, plugin);
    } catch (reason) { message.error((reason as Error).message || t('安装失败')); }
    finally { setBusy(''); }
  };
  const start = (plugin: PluginListItem) => { if (secretsOf(plugin).length) setAsking(plugin.slug); else void install(plugin, {}); };

  // 公司统一装的也算已安装，能直接打开
  const openerOf = (plugin: PluginListItem) => open?.(plugin);

  return {
    loading, error, reload,
    entries: items.filter(plugin => !excludedSlugs?.includes(plugin.slug)).map(plugin => ({
      id: plugin.slug, name: plugin.name, category: plugin.category, keywords: `${plugin.description} ${plugin.slug}`, icon: <PluginAvatar icon={plugin.icon} name={plugin.name} />,
      installed: plugin.installed || !!openerOf(plugin), installing: busy === plugin.slug, install: () => start(plugin),
    })),
    detail: slug => {
      const plugin = items.find(item => item.slug === slug);
      if (!plugin) return null;
      const secrets = secretsOf(plugin);
      const openInstalled = openerOf(plugin);
      return <LibraryDetail key={slug} icon={<PluginAvatar icon={plugin.icon} name={plugin.name} size={24} />} title={plugin.name} actions={plugin.installed || openInstalled
        ? openInstalled && <Button size="small" onClick={openInstalled}>{t('打开')}</Button>
        : asking !== slug && <Button type="primary" size="small" loading={busy === slug} onClick={() => start(plugin)}>{t('安装')}</Button>}>
        {asking === slug && <CredentialsCard title={t('填了凭据才能用')} fields={secrets} busy={busy === slug} onSubmit={values => void install(plugin, values)} onCancel={() => setAsking('')} />}
        <div>{stripMarkdown(plugin.description)}</div>
        <LibraryFacts items={[
          { label: t('技能'), value: plugin.skills_count ? t('{n} 个', { n: plugin.skills_count }) : undefined },
          { label: t('需要'), value: secrets.map(field => field.label || field.key).join(t('、')) },
          { label: t('分类'), value: plugin.category },
          { label: t('安装后'), value: plugin.installed ? undefined : scopeLabel },
          { label: t('版本'), value: `v${plugin.version}` },
        ]} />
      </LibraryDetail>;
    },
  };
}

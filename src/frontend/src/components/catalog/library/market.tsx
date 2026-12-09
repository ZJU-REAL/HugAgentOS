import { useState } from 'react';
import { Button, Modal } from 'antd';
import { t } from '../../../i18n';
import { AskCard, Blank } from '../../ui';
import { CapabilityLibrary } from './CapabilityLibrary';
import { useLibrarySelection } from './selection';
import { useMarketGroups, type MarketSource } from './useMarket';

export function DetailError({ reason, onRetry }: { reason?: string; onRetry: () => void }) {
  return reason ? <AskCard title={reason} actions={<Button type="primary" size="small" onClick={onRetry}>{t('重试')}</Button>} /> : null;
}

/** 在别的页面里装一项：和能力中心的市场是同一个版面，放在弹窗里。 */
export function MarketDialog({ open, title, source, onClose }: { open: boolean; title: string; source: MarketSource; onClose: () => void }) {
  return <Modal open={open} onCancel={onClose} footer={null} width={960} centered destroyOnHidden aria-label={title} className="jx-libDialog">
    <MarketPane title={title} source={source} />
  </Modal>;
}

function MarketPane({ title, source }: { title: string; source: MarketSource }) {
  const [query, setQuery] = useState('');
  const { groups, filter } = useMarketGroups(source, query);
  const selection = useLibrarySelection(groups);
  return <>
    <CapabilityLibrary title={title} filter={filter} actions={source.batch?.head} checks={source.batch?.checks} search={{ value: query, onChange: setQuery }} groups={groups} selection={selection}
      loading={source.loading} error={source.error} onRetry={() => void source.reload()}
      empty={<Blank title={query ? t('未找到“{name}”', { name: query }) : t('市场暂无内容')} />}>
      {source.batch ? source.batch.detail : selection.id && source.detail(selection.id)}
    </CapabilityLibrary>
    {source.dialogs}
  </>;
}

import { message, type MenuProps } from 'antd';
import { Pencil, Power, RefreshCw, Trash2 } from 'lucide-react';
import { deleteKBSpace } from '../../api';
import { t } from '../../i18n';
import { useCatalogStore } from '../../stores';
import type { KBItem } from '../../types';
import { confirmDanger } from '../ui';
import { kbSummary } from './kbModel';

/** 一个知识库能做的事；只能查看的库只有启用和刷新，底下写明它是什么。 */
export function kbMenu(item: KBItem, actions: { onEdit: () => void; onRefresh: () => void; onDeleted: () => void }): MenuProps['items'] {
  const { toggleItem } = useCatalogStore.getState();
  const managed = item.editable || item.deletable || item.uploadable;
  const about = [kbSummary(item), ...(item.tags ?? [])].filter(Boolean).join('\n');
  return [
    ...(item.editable ? [{ key: 'edit', icon: <Pencil />, label: t('改名和简介'), onClick: actions.onEdit }] : []),
    { key: 'power', icon: <Power />, label: item.enabled ? t('停用') : t('启用'), onClick: () => void toggleItem('kb', item.id, !item.enabled) },
    { key: 'refresh', icon: <RefreshCw />, label: t('刷新'), onClick: actions.onRefresh },
    ...(item.deletable ? [{ type: 'divider' as const }, { key: 'delete', icon: <Trash2 />, label: t('删除'), onClick: () => confirmDanger({
      title: t('删除“{name}”？', { name: item.name }), content: item.document_count ? t('其中 {n} 个文档将一并删除，此操作无法恢复。', { n: item.document_count }) : t('此操作无法恢复。'),
      onOk: async () => {
        try { await deleteKBSpace(item.id); actions.onDeleted(); } catch (error) { void message.error(error instanceof Error ? error.message : t('删除失败')); }
      },
    }) }] : []),
    ...(!managed && about ? [{ type: 'divider' as const }, { key: 'about', disabled: true, label: <span className="jx-kbAbout">{about}</span> }] : []),
  ];
}

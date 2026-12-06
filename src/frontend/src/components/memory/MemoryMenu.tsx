import { Switch, Tooltip } from 'antd';
import { GraduationCap, Trash2 } from 'lucide-react';
import { useSettingsStore } from '../../stores';
import { useMemoryNoticeStore, useShowMemoryNotice } from '../../stores/memoryNoticeStore';
import { t } from '../../i18n';
import { MoreMenu, confirmDanger } from '../ui';

/** 记忆怎么记：三个开关、学习设置和清空。 */
export function MemoryMenu({ onLearning }: { onLearning?: () => void }) {
  const { memoryEnabled, memoryWriteEnabled, memoryServiceAvailable, embeddingAvailable, memoryItems, toggleMemory, toggleMemoryWrite, clearMemories } = useSettingsStore();
  const notice = useShowMemoryNotice();
  const setNotice = useMemoryNoticeStore(s => s.setUserPref);
  const option = (key: string, name: string, checked: boolean, disabled: boolean, reason: string, change: (value: boolean) => void) => ({
    key, label: <Tooltip title={disabled ? reason : undefined} placement="left"><label className="jx-memOption" onClick={event => event.stopPropagation()}>
      <span>{name}</span><Switch size="small" aria-label={name} checked={checked} disabled={disabled} onChange={change} /></label></Tooltip>,
  });
  const service = t('记忆服务未启用，请联系管理员');
  return <MoreMenu items={[
    option('write', t('自动记下新的'), memoryWriteEnabled, !memoryServiceAvailable, service, value => void toggleMemoryWrite(value)),
    // 已经打开的随时可以关掉；缺向量模型时只是不能再打开。
    option('keep', t('长期保留'), memoryEnabled, !memoryServiceAvailable || (!embeddingAvailable && !memoryEnabled),
      memoryServiceAvailable ? t('缺少向量模型，请联系管理员') : service, value => void toggleMemory(value)),
    option('notice', t('在对话中显示新增记忆'), notice, false, '', setNotice),
    ...(onLearning || memoryItems.length ? [{ type: 'divider' as const }] : []),
    ...(onLearning ? [{ key: 'learning', icon: <GraduationCap />, label: t('学习设置'), onClick: onLearning }] : []),
    ...(memoryItems.length ? [{ key: 'clear', icon: <Trash2 />, label: t('清空 {n} 条记忆', { n: memoryItems.length }),
      onClick: () => confirmDanger({ title: t('清空 {n} 条记忆？', { n: memoryItems.length }), content: t('此操作无法恢复。'), okText: t('清空'), onOk: clearMemories }) }] : []),
  ]} />;
}

import { useCallback, useEffect, useState } from 'react';
import { Button, message, type MenuProps } from 'antd';
import { Check, Store, Undo2 } from 'lucide-react';
import { t } from '../../i18n';
import { AskCard, confirmAction } from '../ui';

interface Listing { submission_id: string; status: 'pending' | 'approved' | 'rejected'; review_note?: string }

interface ListingsOptions<T> { enabled: boolean; load: () => Promise<T[]>; withdraw: (submissionId: string) => Promise<unknown>; /** 申请对应哪一项能力 */ targetOf: (listing: T) => string }

/** 我提交的上架申请：状态、撤回，以及它们在清单和菜单里怎么显示。 */
export function useListings<T extends Listing>({ enabled, load, withdraw, targetOf }: ListingsOptions<T>) {
  const [listings, setListings] = useState<T[]>([]);
  // 读不到只影响状态标记，不打断用户
  const reload = useCallback(() => load().then(setListings, () => setListings([])), [load]);
  useEffect(() => { if (enabled) void reload(); }, [enabled, reload]);

  // 接口按时间倒序，同一项取最近一次
  const of = (id: string) => listings.find(listing => targetOf(listing) === id);
  const cancel = async (listing: T) => {
    try { await withdraw(listing.submission_id); await reload(); }
    catch (error) { message.error((error as Error).message || t('撤回失败')); }
  };
  const confirmCancel = (listing: T, name: string) => confirmAction({
    title: t('撤回“{name}”的上架申请？', { name }), okText: t('撤回'), onOk: () => cancel(listing),
  });

  return {
    listings, reload, of, cancel, confirmCancel,
    rowState: (id: string) => {
      const status = of(id)?.status;
      return status === 'rejected' ? { note: t('上架被驳回'), error: true } : status === 'pending' ? { note: t('审核中') } : {};
    },
    menuItem: (id: string, name: string, onApply: () => void): NonNullable<MenuProps['items']>[number] => {
      const listing = of(id);
      if (listing?.status === 'pending') return { key: 'listing', icon: <Undo2 />, label: t('撤回上架申请'), onClick: () => confirmCancel(listing, name) };
      if (listing?.status === 'approved') return { key: 'listing', icon: <Store />, label: t('已上架'), extra: <Check />, disabled: true };
      return { key: 'listing', icon: <Store />, label: t('申请上架'), onClick: onApply };
    },
    /** 被驳回时详情最上面的卡片 */
    rejection: (id: string, onEdit: (() => void) | undefined, onApply: () => void) => {
      const listing = of(id);
      if (listing?.status !== 'rejected') return null;
      return <AskCard title={listing.review_note ? t('没有上架：{reason}', { reason: listing.review_note }) : t('没有上架，管理员没写原因')} actions={<>
        {onEdit && <Button type="primary" size="small" onClick={onEdit}>{t('修改')}</Button>}
        <Button type={onEdit ? 'default' : 'primary'} size="small" onClick={onApply}>{t('重新申请')}</Button>
        <Button type="text" size="small" onClick={() => void cancel(listing)}>{t('取消上架申请')}</Button>
      </>} />;
    },
  };
}

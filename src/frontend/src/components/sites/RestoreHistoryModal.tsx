import { useEffect, useState } from 'react';
import { Modal, Radio } from 'antd';
import { t } from '../../i18n';
import { formatMonthDayTime } from '../../utils/date';
import { SkeletonLines } from '../common/LoadState';
import { applicationRequest, type Target } from './applicationApi';

interface Snapshot { id: string; created_at: string }

export function RestoreHistoryModal({ root, target, total, busy, onCancel, onRestore }: {
  root: string; target: Target; total: number; busy: boolean; onCancel: () => void; onRestore: (id: string, revision: string) => Promise<void>;
}) {
  const [history, setHistory] = useState<Snapshot[]>();
  const [revision, setRevision] = useState('');
  const [picked, setPicked] = useState('');
  const [error, setError] = useState('');
  useEffect(() => {
    let live = true;
    // The revision proves nobody changed the table between choosing and restoring.
    Promise.all([
      applicationRequest<{ items: Snapshot[] }>(root + '/history', {}, target),
      applicationRequest<{ revision: string }>(root + '/collection', {}, target),
    ]).then(([data, current]) => { if (live) { setHistory(data.items); setRevision(current.revision); } })
      .catch((failure: Error) => { if (live) setError(failure.message); });
    return () => { live = false; };
  }, [root, target]);
  return <Modal open centered width={400} closable={false} title={t('恢复历史版本')} okText={t('恢复')} cancelText={t('取消')} cancelButtonProps={{ type: 'text' }}
    okButtonProps={{ disabled: !picked }} confirmLoading={busy} onCancel={onCancel} onOk={() => void onRestore(picked, revision).catch(() => undefined)}>
    {error ? <p className="jx-sites-note is-error" role="alert">{error}</p> : !history ? <SkeletonLines />
      : !history.length ? <p className="jx-sites-note">{t('暂无历史版本')}</p>
      : <><Radio.Group className="jx-sites-history" value={picked} onChange={event => setPicked(event.target.value)}
          options={history.map(item => ({ value: item.id, label: formatMonthDayTime(item.created_at) }))} />
        <p className="jx-sites-hint">{t('当前 {n} 条记录将被替换并重新编号，当前版本保留在历史中。', { n: total })}</p></>}
  </Modal>;
}

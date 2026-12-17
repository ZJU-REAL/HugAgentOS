import { useCallback, useEffect, useState } from 'react';
import { Button, Modal, Segmented, message } from 'antd';
import { X } from 'lucide-react';
import { Group, GroupRow, IconButton, Section } from '../ui';
import {
  addLocalGrant,
  getLocalPolicy,
  listLocalGrants,
  listLocalSnapshots,
  removeLocalGrant,
  rollbackLocalFile,
  setLocalPolicy,
  type LocalDisposition,
  type LocalGrant,
  type LocalPolicy,
  type LocalSnapshotFile,
} from '../../api';
import { t } from '../../i18n';
import { DESKTOP_GRANT_FOLDER_EVENT } from '../../constants/events';

/** Desktop local-permissions panel (ticket #06): manage authorized folders and
 *  danger-command policy. Reachable from the deployment switcher. */

const DISPOSITIONS: { value: LocalDisposition; label: string }[] = [
  { value: 'allow', label: t('允许') },
  { value: 'confirm', label: t('询问') },
  { value: 'block', label: t('拦截') },
];

const GRANT_MODES: { value: 'read' | 'readwrite'; label: string }[] = [
  { value: 'readwrite', label: t('读写') },
  { value: 'read', label: t('只读') },
];

const CATEGORIES: { key: keyof LocalPolicy; label: string; def: LocalDisposition }[] = [
  { key: 'out_of_scope', label: t('访问授权目录外的路径'), def: 'confirm' },
  { key: 'delete', label: t('删除文件'), def: 'confirm' },
  { key: 'system_write', label: t('写系统目录'), def: 'block' },
  { key: 'network', label: t('从网络下载'), def: 'confirm' },
  { key: 'privilege', label: t('使用管理员权限'), def: 'block' },
];

function errorReason(err: unknown): string {
  if (err instanceof Error) return err.message;
  const msg = (err as { message?: unknown } | null)?.message;
  return typeof msg === 'string' && msg ? msg : String(err);
}

export default function LocalPermissionsModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [grants, setGrants] = useState<LocalGrant[]>([]);
  const [policy, setPolicy] = useState<LocalPolicy>({});
  const [snaps, setSnaps] = useState<LocalSnapshotFile[]>([]);

  const refresh = useCallback(() => {
    Promise.all([listLocalGrants(), getLocalPolicy(), listLocalSnapshots()])
      .then(([g, p, s]) => {
        setGrants(g);
        setPolicy(p);
        setSnaps(s);
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    if (!open) return;
    const timer = window.setTimeout(refresh, 0);
    return () => window.clearTimeout(timer);
  }, [open, refresh]);

  useEffect(() => {
    if (!open) return;
    const onGrant = (e: Event) => {
      const path = (e as CustomEvent<string>).detail;
      if (!path) return;
      addLocalGrant(path)
        .then(refresh)
        .catch((err) => message.error(t('授权失败：{reason}', { reason: errorReason(err) })));
    };
    window.addEventListener(DESKTOP_GRANT_FOLDER_EVENT, onGrant as EventListener);
    return () => window.removeEventListener(DESKTOP_GRANT_FOLDER_EVENT, onGrant as EventListener);
  }, [open, refresh]);

  const changePolicy = (key: keyof LocalPolicy, value: LocalDisposition) => {
    const next = { ...policy, [key]: value };
    setPolicy(next);
    setLocalPolicy(next).catch((err) =>
      message.error(t('保存策略失败：{reason}', { reason: errorReason(err) })),
    );
  };

  return <Modal open={open} onCancel={onClose} title={t('本机权限')} width={480} centered
    footer={<Button type="primary" onClick={onClose}>{t('完成')}</Button>}>
    <div className="jx-localPerm">
      <Section title={t('已授权目录')}><Group>
        {grants.map((grant) => <GroupRow key={grant.path} label={<span title={grant.path}>{grant.path}</span>}>
          <Segmented aria-label={t('修改 {path} 的授权模式', { path: grant.path })} value={grant.mode} options={GRANT_MODES}
            onChange={(mode) => addLocalGrant(grant.path, mode).then(refresh)
              .catch((err) => message.error(t('保存授权失败：{reason}', { reason: errorReason(err) })))} />
          <IconButton label={t('撤销')} icon={<X />} onClick={() => removeLocalGrant(grant.path).then(refresh)
            .catch((err) => message.error(t('撤销授权失败：{reason}', { reason: errorReason(err) })))} />
        </GroupRow>)}
        <GroupRow label={<Button type="link" onClick={() => { window.location.href = '/__desktop/pick-grant-folder'; }}>{t('添加文件夹')}</Button>} />
      </Group></Section>
      <Section title={t('敏感操作')}><Group>
        {CATEGORIES.map((item) => <GroupRow key={item.key} label={item.label}>
          <Segmented aria-label={item.label} value={(policy[item.key] as LocalDisposition) || item.def} options={DISPOSITIONS}
            onChange={(value) => changePolicy(item.key, value)} />
        </GroupRow>)}
      </Group></Section>
      {snaps.length > 0 && <Section title={t('最近修改的文件')}>
        {snaps.map((snap) => <div key={snap.path} className="jx-localPerm-file">
          <span title={snap.path}>{snap.path.split(/[/\\]/).pop()}</span><small>{t('{count} 个版本', { count: snap.count })}</small>
          <Button size="small" onClick={() => rollbackLocalFile(snap.path).then(refresh)
            .catch((err) => message.error(t('回滚失败：{reason}', { reason: errorReason(err) })))}>{t('恢复上一版')}</Button>
        </div>)}
      </Section>}
    </div>
  </Modal>;
}

import { useCallback, useEffect, useRef, useState } from 'react';
import { Button, Checkbox, Input, Select, message } from 'antd';
import { commitCapabilityChanges, previewCapabilityChanges, type CapabilityChangeChoices, type CapabilityChangePreview } from '../../api';
import { t } from '../../i18n';
import { useAuthStore } from '../../stores/authStore';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { useDesktopCapabilityStore } from '../../stores/desktopCapabilityStore';
import { DetailError, LibraryDetail, LibrarySection } from './library';

type Change = CapabilityChangePreview['changes'][number];
type Choice = CapabilityChangeChoices[string];

const SECRET = /-----BEGIN .*PRIVATE KEY-----|(?:api[_-]?key|token|password|secret|authorization)["']?\s*[=:]\s*\S+/i;
const FORK_KEY = /^[a-z0-9][a-z0-9_-]{0,62}$/;

/** 把本机改过的能力提交到云端：逐个文件决定用哪一份。 */
export function CapabilityChanges({ name, installId, onClose }: { name: string; installId: string; onClose: () => void }) {
  const [preview, setPreview] = useState<CapabilityChangePreview>();
  const [choices, setChoices] = useState<CapabilityChangeChoices>({});
  const [loadError, setLoadError] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [acknowledged, setAcknowledged] = useState(false);
  const [forkKey, setForkKey] = useState('');
  const userId = useAuthStore(state => state.authUser?.user_id);
  const serverBase = useDeploymentModeStore(state => state.serverBase);
  const opened = useRef({ userId, serverBase });
  const alive = useRef(true);

  const load = useCallback(async () => {
    setLoadError('');
    try { const value = await previewCapabilityChanges(installId); if (alive.current) setPreview(value); }
    catch (reason) { if (alive.current) setLoadError((reason as Error).message || t('加载详情失败')); }
  }, [installId]);
  useEffect(() => { alive.current = true; void load(); return () => { alive.current = false; }; }, [load]);
  // 换了账号或服务器，这份对比就不作数了
  useEffect(() => { if (opened.current.userId !== userId || opened.current.serverBase !== serverBase) onClose(); }, [userId, serverBase, onClose]);

  const changes = preview?.changes ?? [];
  const needsFork = !!preview && !preview.can_edit;
  const sensitive = new Set([...(preview?.sensitive_paths ?? []), ...Object.entries(choices).filter(([, choice]) => SECRET.test(choice.content ?? '')).map(([path]) => path)]);
  const ready = changes.length > 0 && (needsFork ? FORK_KEY.test(forkKey) : !changes.some(row => row.conflict && !choices[row.path])) && (!sensitive.size || acknowledged);

  const submit = async () => {
    if (!preview) return;
    setBusy(true);
    setError('');
    try {
      const result = await commitCapabilityChanges({ preview_id: preview.preview_id, choices, acknowledge_sensitive: acknowledged, ...(forkKey.trim() ? { fork_key: forkKey.trim() } : {}) });
      if (!alive.current) return;
      if (!result.applied) message.info(t('文件已保存到云端，尚未启用为云端能力'));
      else if (!result.local_applied && !forkKey.trim()) message.info(t('云端已保存，本地内容未自动应用'));
      else message.success(t('已提交到云端'));
      useDesktopCapabilityStore.getState().reloadAll();
      onClose();
    } catch (reason) { if (alive.current) setError((reason as Error).message); }
    finally { if (alive.current) setBusy(false); }
  };

  return <LibraryDetail wide title={name} actions={<>
    <Button type="primary" size="small" loading={busy} disabled={!ready} onClick={() => void submit()}>{t('提交到云端')}</Button>
    <Button type="text" size="small" disabled={busy} onClick={onClose}>{t('取消')}</Button>
  </>}>
    <DetailError reason={loadError} onRetry={() => void load()} />
    {error && <div className="jx-libError" role="alert">{error}</div>}
    {needsFork && <LibrarySection title={t('云端的这一份你不能改，存成你自己的副本')}><Input aria-label={t('副本标识')} placeholder="sales-weekly-copy" value={forkKey} onChange={event => setForkKey(event.target.value)} /></LibrarySection>}
    {preview && !changes.length && <div>{t('本地和云端一致')}</div>}
    {changes.map(row => <ChangeRow key={row.path} row={row} choice={choices[row.path]} locked={needsFork} onChoose={choice => setChoices(current => ({ ...current, [row.path]: choice }))} />)}
    {sensitive.size > 0 && <Checkbox checked={acknowledged} onChange={event => setAcknowledged(event.target.checked)}>{t('{files} 可能含密钥，仍然上传', { files: [...sensitive].join(t('、')) })}</Checkbox>}
  </LibraryDetail>;
}

function ChangeRow({ row, choice, locked, onChoose }: { row: Change; choice?: Choice; locked: boolean; onChoose: (choice: Choice) => void }) {
  const [open, setOpen] = useState(row.conflict);
  const text = (value: string | null) => (value === null ? t('文件不存在') : row.binary ? t('二进制文件') : value.slice(0, 20000));
  return <section className="jx-change">
    <header>
      <button type="button" className="jx-changePath" aria-expanded={open} onClick={() => setOpen(!open)}>{row.path}</button>
      {!locked && <Select size="small" aria-label={t('{file} 用哪一份', { file: row.path })} value={choice?.side} placeholder={row.conflict ? t('选一份') : t('自动合并')} popupMatchSelectWidth={false}
        onChange={side => onChoose({ side, ...(side === 'manual' ? { content: row.local ?? row.cloud ?? '' } : {}) })}
        options={[
          { value: 'local', label: t('用本地版本') }, { value: 'cloud', label: t('用云端版本') },
          ...(row.local !== null && row.cloud !== null ? [{ value: 'both', label: t('两份都保留') }] : []),
          ...(row.binary ? [] : [{ value: 'manual', label: t('手动合并') }]),
        ]} />}
      {row.conflict && !choice && <span className="jx-libError">{t('两边都改了')}</span>}
    </header>
    {choice?.side === 'both' && <Input aria-label={t('本地那份存成')} placeholder={t('本地那份存成')} value={choice.alternate_path ?? ''} onChange={event => onChoose({ ...choice, alternate_path: event.target.value })} />}
    {open && <div className="jx-changeSides">{(['local', 'cloud'] as const).map(side => <div key={side}><span>{side === 'local' ? t('本地') : t('云端')}</span><pre>{text(row[side])}</pre></div>)}</div>}
    {choice?.side === 'manual' && <><span>{t('合并后')}</span><Input.TextArea aria-label={t('合并后')} autoSize={{ minRows: 4, maxRows: 16 }} value={choice.content ?? ''} onChange={event => onChoose({ ...choice, content: event.target.value })} /></>}
  </section>;
}

import { useCallback, useEffect, useRef, useState, type ComponentProps, type ComponentType, type ReactNode } from 'react';
import { Button, Segmented, Select, message, type MenuProps } from 'antd';
import { Check, Cloud, Copy, Download, Laptop, Layers, Pencil, Plus, RefreshCw, Trash2, Upload } from 'lucide-react';
import { type RequestTarget } from '../../api';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { formatDateKey, formatDateTime } from '../../utils/date';
import { saveBlob } from '../../utils/download';
import { t } from '../../i18n';
import { CapabilityLibrary, DetailError, LibraryDetail, useLibrarySelection, type LibraryGroup } from '../catalog/library';
import { AskCard, Blank, List, MoreMenu, Row, confirmDanger, confirmAction } from '../ui';
import { promptFetch } from './promptApi';
import { PromptDialogs, type PromptDialog } from './PromptDialogs';
import { PromptParts } from './PromptParts';
import { PromptPreview } from './PromptPreview';
import { mergeNotice, normalizeDetail, saveVersion } from './promptSave';
import type { AssembledPreview, PromptKind, PromptPart, PromptVersion, PromptVersionDetail } from './promptTypes';
import './prompts.css';
import { LOCAL_TARGET_HEADER } from '../../constants/routes';

const API = '/v1/admin/prompts';
const MAIN_KINDS = ['system', 'turbo', 'desktop'];
interface PromptsEditorProps {
  token: string; fetchFn?: typeof promptFetch;
  /** 清单标题下的分段切换 */
  tabs?: ReactNode;
  /** 自带标题行的版面（后台），传了就不再画清单标题和 tabs */
  library?: ComponentType<Omit<ComponentProps<typeof CapabilityLibrary>, 'title' | 'tabs'>>;
}

/** 整个编辑器连着一个后端：草稿、启用和导入导出都在同一处。桌面端可以在云端和本机之间切换。 */
export function PromptsEditor({ token, fetchFn = promptFetch, tabs, library }: PromptsEditorProps) {
  const dual = useDeploymentModeStore(state => state.provisionMode === 'dual');
  const activeLocal = useDeploymentModeStore(state => state.activeLocal);
  const [target, setTarget] = useState<RequestTarget>(() => activeLocal ? 'local' : 'cloud');
  const targetedFetch = useCallback<typeof promptFetch>((auth, path, options = {}) => {
    const headers = new Headers(options.headers);
    if (dual) headers.set(LOCAL_TARGET_HEADER, target);
    return fetchFn(auth, path, { ...options, headers: Object.fromEntries(headers.entries()) });
  }, [fetchFn, dual, target]);
  const next = target === 'cloud' ? 'local' : 'cloud';
  const switchItem = dual ? { key: 'target', icon: next === 'local' ? <Laptop /> : <Cloud />, label: next === 'local' ? t('切换到本机') : t('切换到云端'), onClick: () => {
    confirmAction({ title: next === 'local' ? t('切换到本机？') : t('切换到云端？'), content: t('没保存的修改会丢失'), okText: t('切换'), onOk: () => setTarget(next) });
  } } : undefined;
  return <PromptLibrary key={target} token={token} fetchFn={targetedFetch} tabs={tabs} library={library} switchItem={switchItem} />;
}

function PromptLibrary({ token, fetchFn, tabs, library: Library = CapabilityLibrary, switchItem }: Required<Pick<PromptsEditorProps, 'token' | 'fetchFn'>> & Pick<PromptsEditorProps, 'tabs' | 'library'> & { switchItem?: NonNullable<MenuProps['items']>[number] }) {
  const [kinds, setKinds] = useState<PromptKind[]>([]);
  const [state, setState] = useState<'loading' | 'ready' | 'failed'>('loading');
  const [query, setQuery] = useState('');
  const [creating, setCreating] = useState(false);
  const loadKinds = useCallback(() => fetchFn(token, `${API}/kinds`).then(({ data }) => { setKinds(data?.kinds ?? []); setState('ready'); })
    .catch(() => setState(current => current === 'ready' ? current : 'failed')), [fetchFn, token]);
  useEffect(() => { void loadKinds(); }, [loadKinds]);

  const name = (kind: PromptKind) => kind.builtin ? t(kind.label) : kind.label;
  const removeKind = (kind: PromptKind) => confirmDanger({ title: t('删除分类“{name}”？', { name: name(kind) }), content: t('所有版本一起删除，用它的模式改用默认提示词。'), onOk: async () => {
    try { await fetchFn(token, `${API}/kinds/${encodeURIComponent(kind.key)}`, { method: 'DELETE' }); await loadKinds(); } catch (reason) { message.error((reason as Error).message); }
  } });
  const visible = kinds.filter(kind => kind.visible !== false && name(kind).toLowerCase().includes(query.trim().toLowerCase()));
  const rows = (items: PromptKind[]) => items.map(kind => ({ id: kind.key, name: name(kind), menu: kind.builtin ? undefined : [{ key: 'delete', icon: <Trash2 />, label: t('删除分类'), onClick: () => removeKind(kind) }] }));
  const groups: LibraryGroup[] = [
    { key: 'main', rows: rows(MAIN_KINDS.flatMap(key => visible.find(kind => kind.key === key) ?? [])) },
    { key: 'scene', title: t('场景'), rows: rows(visible.filter(kind => kind.builtin && !MAIN_KINDS.includes(kind.key))) },
    { key: 'own', title: t('自建'), rows: rows(visible.filter(kind => !kind.builtin)) },
  ];
  const selection = useLibrarySelection(groups);
  const kind = kinds.find(item => item.key === selection.id);

  return <><Library {...(Library === CapabilityLibrary ? { title: t('提示词'), tabs } : {})} search={{ value: query, onChange: setQuery, placeholder: t('搜索提示词') }} actions={<Button size={Library === CapabilityLibrary ? 'small' : undefined} icon={<Plus />} onClick={() => setCreating(true)}>{t('新建')}</Button>}
    groups={groups} selection={selection} loading={state === 'loading'} error={state === 'failed' ? t('提示词加载失败') : null} onRetry={() => void loadKinds()} empty={<Blank title={t('未找到“{name}”', { name: query })} />}>
    {kind && <PromptDetail key={kind.key} token={token} fetchFn={fetchFn} kind={kind} title={name(kind)} switchItem={switchItem} />}
  </Library>
  {creating && <PromptDialogs open="kind" versions={[]} onClose={() => setCreating(false)} onSubmit={async values => {
    await fetchFn(token, `${API}/kinds`, { method: 'POST', body: JSON.stringify({ key: values.key.trim(), label: values.label.trim() }) });
    setCreating(false); await loadKinds(); selection.select(values.key.trim());
  }} />}</>;
}

interface PromptDetailProps { token: string; fetchFn: typeof promptFetch; kind: PromptKind; title: string; switchItem?: NonNullable<MenuProps['items']>[number] }

function PromptDetail({ token, fetchFn, kind, title, switchItem }: PromptDetailProps) {
  const [versions, setVersions] = useState<PromptVersion[]>([]);
  const [saved, setSaved] = useState<PromptVersionDetail | null>(null);
  const [draft, setDraft] = useState<PromptVersionDetail | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState<'save' | 'preview' | null>(null);
  const [preview, setPreview] = useState<{ assembled?: AssembledPreview; parts: PromptPart[]; name: string; dirty: boolean } | null>(null);
  const [dialog, setDialog] = useState<{ type: PromptDialog; version?: PromptVersion } | null>(null);
  const [tab, setTab] = useState<'content' | 'versions'>('content');
  const [badFile, setBadFile] = useState('');
  const file = useRef<HTMLInputElement>(null);
  const dirty = !!draft && JSON.stringify(draft) !== JSON.stringify(saved);
  const path = (id: string) => `${API}/versions/${kind.key}/${encodeURIComponent(id)}`;

  const load = useCallback(async (id?: string) => {
    setError('');
    try {
      const list: PromptVersion[] = (await fetchFn(token, `${API}/versions?kind=${kind.key}`)).data?.versions ?? [];
      setVersions(list);
      const chosen = list.find(item => item.id === id) ?? list.find(item => item.is_active) ?? list[0];
      const fetched = chosen ? (await fetchFn(token, `${API}/versions/${kind.key}/${encodeURIComponent(chosen.id)}`)).data as PromptVersionDetail : null;
      const detail = fetched && normalizeDetail({ ...fetched, is_active: chosen!.is_active });
      setSaved(detail); setDraft(detail);
    } catch (reason) { setError((reason as Error).message); }
  }, [fetchFn, token, kind.key]);
  useEffect(() => { void load(); }, [load]);

  const call = async (url: string, init: RequestInit, then?: string) => { try { const res = await fetchFn(token, url, init); await load(then ?? draft?.id); return res; } catch (reason) { message.error((reason as Error).message); return null; } };
  const refreshList = async () => { try { setVersions((await fetchFn(token, `${API}/versions?kind=${kind.key}`)).data?.versions ?? []); } catch { /* 列表下次刷新再读 */ } };
  /** 保存版本；别人同时存过时后端自动合并，编辑器换成合并后的结果，并提示合并情况。 */
  const persist = async (version: PromptVersionDetail) => {
    const { version: next, merge } = await saveVersion(saved!, version, { request: (url, init) => fetchFn(token, url, init), path: path(version.id) });
    setSaved(next); setDraft(next); await refreshList();
    const notice = mergeNotice(merge, version, next);
    message[notice.level](notice.text);
  };
  const save = async () => { setBusy('save'); try { await persist(draft!); } catch (reason) { message.error((reason as Error).message); } finally { setBusy(null); } };
  const open = (id: string) => {
    if (!dirty) { void load(id); return; }
    confirmDanger({ title: t('换版本？'), content: t('未保存的修改将丢失。'), okText: t('换版本'), onOk: () => load(id) });
  };
  /** 预览任一版本；正在编辑的版本用编辑中的内容。 */
  const showPreview = async (target: PromptVersion = draft!) => {
    const editing = target.id === draft?.id;
    setBusy('preview');
    try {
      const parts = editing ? draft!.parts : ((await fetchFn(token, path(target.id))).data as PromptVersionDetail).parts;
      const assembled = kind.preview ? (await fetchFn(token, `${API}/${kind.preview}`, { method: 'POST', body: JSON.stringify({ version_id: target.id, ...(editing ? { parts } : {}) }) })).data : undefined;
      setPreview({ assembled, parts, name: target.name || target.id, dirty: editing && dirty });
    } catch (reason) { message.error((reason as Error).message); } finally { setBusy(null); }
  };
  const activate = (target: PromptVersion = draft!) => confirmAction({ title: t('启用版本“{name}”？', { name: target.name || target.id }), content: t('启用后新对话立即使用该版本。'), okText: t('启用'), onOk: () => call(`${path(target.id)}/activate`, { method: 'POST' }, draft?.id) });
  const remove = (target: PromptVersion) => confirmDanger({ title: t('删除版本“{name}”？', { name: target.name || target.id }), content: t('删除后无法恢复。'), onOk: async () => { await call(path(target.id), { method: 'DELETE' }, target.id === draft?.id ? '' : draft?.id); } });
  const seed = () => confirmAction({ title: t('补齐默认版本？'), content: t('只加缺少的，不改现有内容。'), okText: t('补齐'), onOk: () => call(`${API}/versions/seed`, { method: 'POST' }) });
  const exportAll = async () => {
    try { saveBlob(new Blob([JSON.stringify((await fetchFn(token, `${API}/snapshot`)).data, null, 2)], { type: 'application/json' }), `prompt-snapshot-${formatDateKey(new Date())}.json`); } catch (reason) { message.error((reason as Error).message); }
  };
  const importFile = async (source: File) => {
    let data: unknown;
    try { data = JSON.parse(await source.text()); } catch { data = null; }
    // 早先只导出当前系统提示词的片段，是一个数组；现在导出的是全部版本。
    const parts = Array.isArray(data);
    if (!parts && !(data && typeof data === 'object' && 'blocks' in data)) { setBadFile(source.name); return; }
    setBadFile('');
    const dialogRef = confirmAction({ title: t('导入会覆盖现有提示词'), content: parts ? t('同名片段会换掉。') : t('现有版本和提示词中心都会换掉，不能撤销。'), okText: t('导入'), okButtonProps: { danger: true }, footer: (_, { OkBtn, CancelBtn }) => <><CancelBtn /><Button onClick={() => void exportAll()}>{t('导出备份')}</Button><OkBtn /></>,
      onOk: async () => { const res = await call(parts ? `${API}/import` : `${API}/snapshot`, { method: 'POST', body: JSON.stringify(parts ? { parts: data, overwrite: true } : data) }); if (res) message.success(t('已导入')); dialogRef.destroy(); } });
  };
  const submitDialog = async (values: Record<string, string>) => {
    const source = dialog?.version ?? draft!;
    if (dialog?.type === 'rename') { await persist({ ...draft!, name: values.name, description: values.description ?? '' }); setDialog(null); return; }
    const copying = dialog?.type === 'copy', from = copying ? source.id : values.from_id, id = values.id.trim();
    await fetchFn(token, `${API}/versions`, { method: 'POST', body: JSON.stringify({ id, kind: kind.key, name: copying ? t('{name} 副本', { name: source.name || source.id }) : values.name, description: copying ? source.description : values.description ?? '', ...(from ? { from_id: from } : { parts: [] }) }) });
    setTab('content');
    setDialog(null); await load(id);
  };

  if (preview) return <PromptPreview title={kind.preview ? t('{kind}：{name}', { kind: title, name: preview.name }) : preview.name} dirty={preview.dirty} parts={[...preview.parts].filter(part => part.is_enabled !== false).sort((a, b) => (a.sort_order ?? 0) - (b.sort_order ?? 0))} assembled={preview.assembled} onBack={() => setPreview(null)} />;
  const menu: MenuProps['items'] = [
    ...(draft && !draft.is_active ? [{ key: 'use', icon: <Check />, label: t('启用此版本'), disabled: dirty, onClick: () => activate() }] : []),
    { key: 'copy', icon: <Copy />, label: t('复制版本'), disabled: !draft, onClick: () => setDialog({ type: 'copy' }) }, { key: 'rename', icon: <Pencil />, label: t('编辑名称和说明'), disabled: !draft, onClick: () => setDialog({ type: 'rename' }) },
    ...(draft && !draft.is_active ? [{ key: 'delete', icon: <Trash2 />, label: t('删除版本'), onClick: () => remove(draft) }] : []), { type: 'divider' },
    { key: 'export', icon: <Download />, label: t('导出全部'), onClick: () => void exportAll() }, { key: 'import', icon: <Upload />, label: t('导入'), onClick: () => file.current?.click() },
    { key: 'seed', icon: <Layers />, label: t('补齐默认版本'), onClick: seed }, { key: 'reload', icon: <RefreshCw />, label: t('刷新'), disabled: dirty, onClick: () => void load(draft?.id) }, ...(switchItem ? [switchItem] : []),
  ];
  const versionList = <div className="jx-promptVersions">
    <div className="jx-promptBar"><Button size="small" icon={<Plus />} onClick={() => setDialog({ type: 'version' })}>{t('新建版本')}</Button><span className="jx-promptNote">{t('共 {n} 个版本', { n: versions.length })}</span></div>
    <List>{versions.map(item => <Row key={item.id} title={item.name || item.id} selected={item.id === draft?.id}
      detail={[item.id, t('{n} 个片段', { n: item.parts_count }), item.description].filter(Boolean).join(t('，'))}
      end={item.is_active ? <span className="jx-promptActive">{t('使用中')}</span> : item.updated_at && formatDateTime(item.updated_at)}
      actions={<><Button size="small" loading={busy === 'preview'} onClick={() => void showPreview(item)}>{t('预览')}</Button>
        <Button size="small" onClick={() => { open(item.id); setTab('content'); }}>{t('编辑')}</Button>
        {!item.is_active && <Button size="small" onClick={() => activate(item)}>{t('启用')}</Button>}
        <MoreMenu items={[{ key: 'copy', icon: <Copy />, label: t('复制版本'), onClick: () => setDialog({ type: 'copy', version: item }) },
          ...(item.is_active ? [] : [{ type: 'divider' as const }, { key: 'delete', icon: <Trash2 />, label: t('删除版本'), onClick: () => remove(item) }])]} /></>} />)}</List>
  </div>;
  return <LibraryDetail title={title} menu={menu} actions={<>
    {draft && tab === 'content' && <Select size="small" aria-label={t('版本')} popupMatchSelectWidth={false} value={draft.id} onChange={open} options={versions.map(item => ({ value: item.id, label: item.is_active ? t('{name}（使用中）', { name: item.name || item.id }) : item.name || item.id }))}
      popupRender={list => <>{list}<Button type="text" size="small" icon={<Plus />} onClick={() => setDialog({ type: 'version' })}>{t('新建版本')}</Button></>} />}
    {dirty && <Button type="primary" size="small" loading={busy === 'save'} onClick={() => void save()}>{t('保存')}</Button>}
    {draft && tab === 'content' && <Button size="small" loading={busy === 'preview'} onClick={() => void showPreview()}>{t('预览')}</Button>}
  </>}>
    <Segmented className="jx-promptTabs" value={tab} onChange={setTab} options={[{ value: 'content', label: draft ? t('内容：{name}', { name: draft.name || draft.id }) : t('内容') }, { value: 'versions', label: t('版本 {n}', { n: versions.length }) }]} />
    <input ref={file} type="file" accept=".json" hidden onChange={event => { const picked = event.target.files?.[0]; event.target.value = ''; if (picked) void importFile(picked); }} />
    {badFile && <AskCard title={t('{name} 中没有提示词', { name: badFile })} actions={<><Button type="primary" size="small" onClick={() => file.current?.click()}>{t('重新选择')}</Button><Button type="text" size="small" onClick={() => setBadFile('')}>{t('取消')}</Button></>} />}
    <DetailError reason={error} onRetry={() => void load(draft?.id)} />
    {tab === 'versions' && versionList}
    {tab === 'content' && draft?.is_active === false && <AskCard title={t('该版本未启用，修改保存后不影响新对话')} actions={<Button size="small" disabled={dirty} onClick={() => activate()}>{t('启用此版本')}</Button>} />}
    {draft && tab === 'content' && <PromptParts key={draft.id} parts={draft.parts} onChange={parts => setDraft({ ...draft, parts })}
      loadDefault={kind.key === 'system' && draft.is_active ? async partId => {
        const content = (await fetchFn(token, `${API}/parts/${partId}`)).data?.filesystem_content ?? null;
        if (content === null) message.info(t('该片段没有默认内容'));
        return content;
      } : undefined} />}
    {dialog && <PromptDialogs open={dialog.type} version={dialog.version ?? draft ?? undefined} versions={versions} onClose={() => setDialog(null)} onSubmit={submitDialog} />}
  </LibraryDetail>;
}

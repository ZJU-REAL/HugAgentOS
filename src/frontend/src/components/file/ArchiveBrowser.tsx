import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { Button, Input } from 'antd';
import { ArrowLeft, Download, Folder, Search, X } from 'lucide-react';
import { authFetch, unwrapData } from '../../api';
import { t } from '../../i18n';
import type { ResourceItem } from '../../types';
import { artifactOrigin, type ArtifactLocation } from '../../utils/artifactAccess';
import { archiveChildren, archiveError, archiveUrl, type ArchiveEntry, type ArchiveListing } from '../../utils/archiveBrowser';
import { formatPreviewBytes } from '../../utils/filePreviewSafety';
import { Blank, FileGlyph, IconButton, List, Row, Section } from '../ui';
import { DockButton, DockGroup, DockSlot, ViewerLoading, ViewerMessage } from './viewer';
import './ArchiveBrowser.css';

/** Unreadable here, but fine once the archive is unpacked; everything else is broken. */
const NEEDS_UNPACKING = ['archive_encrypted', 'archive_member_too_large', 'archive_compression_unsupported'];

interface Props {
  file: ArtifactLocation & { name: string; size?: number };
  renderMember: (item: ResourceItem) => ReactNode;
}

export function ArchiveBrowser({ file, renderMember }: Props) {
  const url = archiveUrl(file);
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<{ url: string; data?: ArchiveListing; error?: string }>({ url: '' });
  const [folder, setFolder] = useState('');
  const [selected, setSelected] = useState<ArchiveEntry | null>(null);
  const [search, setSearch] = useState('');
  const [searching, setSearching] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    async function load() {
      try {
        if (!url) throw new Error(t('此文件无法在线浏览，请下载后解压'));
        const response = await authFetch(url, { signal: controller.signal });
        const payload = await response.json();
        if (!response.ok) throw new Error(
          response.status === 401 || response.status === 403 || response.status === 404
            ? t('文件不存在或无权访问') : archiveError(payload.detail),
        );
        const data = unwrapData<ArchiveListing>(payload);
        if (active) setState({ url, data });
      } catch (error) {
        if (active) setState({ url, error: error instanceof Error ? error.message : archiveError(null) });
      }
    }
    void load();
    return () => { active = false; controller.abort(); };
  }, [url, attempt]);

  const retry = () => { setState({ url: '' }); setAttempt(value => value + 1); };
  if (state.url !== url) return <ViewerLoading />;
  if (state.error) return <ViewerMessage text={state.error}><Button size="small" onClick={retry}>{t('重试')}</Button></ViewerMessage>;
  if (!state.data) return null;

  const navigate = (next: string) => { setFolder(next); setSelected(null); setSearch(''); setSearching(false); };
  const archiveName = file.name.replace(/\.[^.]+$/, '');
  const parent = folder.split('/').slice(0, -1).join('/');
  const base = (path: string) => path.split('/').pop() || path;
  const children = archiveChildren(state.data.entries, folder).filter(entry =>
    base(entry.path).toLocaleLowerCase().includes(search.toLocaleLowerCase()));
  const memberUrl = selected ? archiveUrl(file, selected.path) : '';
  const member: ResourceItem | null = selected ? {
    id: url + ':' + selected.path,
    type: 'document',
    name: base(selected.path),
    size: selected.size,
    download_url: memberUrl,
    origin: artifactOrigin(file),
    created_at: '',
    // Treat active text as text. Never render archive HTML/SVG in the app origin.
    mime_type: /\.(html?|svg)$/i.test(selected.path) ? 'text/plain' : undefined,
  } : null;

  const row = (entry: ArchiveEntry) => {
    const name = base(entry.path);
    const readable = entry.is_dir || entry.readable;
    return <Row key={entry.path} title={name} icon={entry.is_dir ? <Folder /> : <FileGlyph name={name} />} muted={!readable}
      detail={readable ? undefined : archiveError(entry.reason)} end={entry.is_dir || !readable ? undefined : formatPreviewBytes(entry.size)}
      onClick={readable ? () => { if (entry.is_dir) navigate(entry.path); else setSelected(entry); } : undefined}
      actions={!entry.is_dir && entry.readable && <>
        <Button size="small" onClick={() => setSelected(entry)}>{t('查看')}</Button>
        <IconButton label={t('下载 {name}', { name })} icon={<Download />} href={archiveUrl(file, entry.path)} download={name} />
      </>} />;
  };
  const groups: Array<[string, ArchiveEntry[]]> = [
    ['', children.filter(entry => entry.is_dir || entry.readable)],
    [t('需下载解压后查看'), children.filter(entry => !entry.is_dir && !entry.readable && NEEDS_UNPACKING.includes(entry.reason || ''))],
    [t('无法读取'), children.filter(entry => !entry.is_dir && !entry.readable && !NEEDS_UNPACKING.includes(entry.reason || ''))],
  ];

  if (member) return <div className="jx-archive" key={member.id}>
    <DockSlot><DockGroup>
      <DockButton icon={<ArrowLeft />} aria-label={t('返回文件列表')} onClick={() => setSelected(null)}>{folder ? base(folder) : archiveName}</DockButton>
      <span className="jx-dock-note">{member.name}</span>
      <IconButton label={t('下载 {name}', { name: member.name })} icon={<Download />} href={memberUrl} download={member.name} />
    </DockGroup></DockSlot>
    {renderMember(member)}
  </div>;

  return <div className="jx-archive"><div className="jx-archive-page">
    <h1>{folder ? base(folder) : archiveName}</h1>
    {children.length === 0
      ? <Blank title={search ? t('未找到“{name}”', { name: search }) : t('文件夹为空')}
        action={search ? <Button size="small" onClick={() => setSearch('')}>{t('清除搜索')}</Button>
          : folder ? <Button size="small" onClick={() => navigate(parent)}>{t('返回上级')}</Button> : undefined} />
      : groups.map(([title, entries]) => entries.length > 0 && <Section key={title} title={title}><List>{entries.map(row)}</List></Section>)}
    <DockSlot>
      {folder && <DockGroup><DockButton icon={<ArrowLeft />} aria-label={t('上级目录')} onClick={() => navigate(parent)}>{parent ? base(parent) : archiveName}</DockButton></DockGroup>}
      <DockGroup>
        <span className="jx-dock-note">{state.data.blocked_count > 0
          ? t('{n} 项，隐藏了 {blocked} 个不安全路径', { n: children.length, blocked: state.data.blocked_count }) : t('{n} 项', { n: children.length })}</span>
        {searching
          ? <Input size="small" autoFocus variant="borderless" className="jx-archive-search" value={search} prefix={<Search />} placeholder={t('搜索当前目录')}
            aria-label={t('搜索当前目录')} onChange={event => setSearch(event.target.value)}
            suffix={<X role="button" aria-label={t('关闭搜索')} onClick={() => { setSearch(''); setSearching(false); }} />} />
          : <IconButton label={t('搜索当前目录')} icon={<Search />} onClick={() => setSearching(true)} />}
      </DockGroup>
    </DockSlot>
  </div></div>;
}

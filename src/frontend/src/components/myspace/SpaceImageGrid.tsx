import { useEffect, useRef, useState } from 'react';
import type { MenuProps } from 'antd';
import { Download } from 'lucide-react';
import { authFetch, getApiUrl } from '../../api';
import { t } from '../../i18n';
import { IconButton, MoreMenu } from '../ui';
import { spaceQuery, type SpaceEntry } from './spaceFilesApi';
import { LOCAL_TARGET_HEADER } from '../../constants/routes';

const vectorImage = (name: string) => /\.svgz?$/i.test(name);

/** Fetch `url` with the session and return an object URL; null when the server has no such route. */
async function fetchImage(url: string, signal: AbortSignal): Promise<string | null> {
  const response = await authFetch(url, { signal, headers: { [LOCAL_TARGET_HEADER]: 'cloud' } });
  if (response.status === 404 || response.status === 405) return null;
  if (!response.ok) throw new Error(String(response.status));
  return URL.createObjectURL(await response.blob());
}

/**
 * A server-side thumbnail (a few KB) instead of the full original, requested only once the
 * tile scrolls near the viewport. The URL carries the file version, so the browser cache can
 * reuse it until the file changes. Vector images, and backends without thumbnails, fall back
 * to the original file.
 */
function Thumbnail({ space, entry }: { space: string; entry: SpaceEntry }) {
  const ref = useRef<HTMLSpanElement>(null);
  const [visible, setVisible] = useState(typeof IntersectionObserver === 'undefined');
  const [url, setUrl] = useState('');
  useEffect(() => {
    const node = ref.current;
    if (visible || !node) return;
    const observer = new IntersectionObserver(items => { if (items.some(item => item.isIntersecting)) setVisible(true); }, { rootMargin: '200px' });
    observer.observe(node);
    return () => observer.disconnect();
  }, [visible]);
  useEffect(() => {
    if (!visible) return;
    const controller = new AbortController();
    let objectUrl = '';
    const query = spaceQuery(space, entry.path);
    const original = `${getApiUrl()}/v1/myspace/content?${query}`;
    const width = window.devicePixelRatio > 1.5 ? 480 : 320;
    const version = encodeURIComponent(entry.etag || entry.version || entry.modified_at || '');
    const load = async () => {
      if (!vectorImage(entry.name)) objectUrl = await fetchImage(`${getApiUrl()}/v1/myspace/content/thumbnail?${query}&w=${width}&v=${version}`, controller.signal) || '';
      if (!objectUrl) objectUrl = await fetchImage(original, controller.signal) || '';
      if (controller.signal.aborted) URL.revokeObjectURL(objectUrl); else setUrl(objectUrl);
    };
    load().catch(() => { if (!controller.signal.aborted) setUrl(''); });
    return () => { controller.abort(); if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [visible, space, entry.path, entry.name, entry.etag, entry.version, entry.modified_at]);
  return url ? <img src={url} alt={entry.name} decoding="async" /> : <span ref={ref} className="jx-spaceImageBlank" />;
}

export function SpaceImageGrid({ space, entries, menu, onOpen, onDownload }: {
  space: string; entries: SpaceEntry[]; menu: (entry: SpaceEntry) => MenuProps['items'];
  onOpen: (entry: SpaceEntry) => void; onDownload: (entry: SpaceEntry) => void;
}) {
  return <div className="jx-spaceImages">{entries.map(entry => <figure key={entry.path} className="jx-revealHost" role="button" tabIndex={0} aria-label={entry.name}
    onClick={() => onOpen(entry)} onKeyDown={event => { if (event.key === 'Enter' && event.target === event.currentTarget) onOpen(entry); }}>
    <Thumbnail space={space} entry={entry} />
    <figcaption>{entry.name}</figcaption>
    {/* layout-ok: two icon buttons over one picture */}
    <span className="jx-spaceImageActions jx-reveal" onClick={event => event.stopPropagation()}>
      <IconButton label={t('下载')} icon={<Download />} onClick={() => onDownload(entry)} />
      <MoreMenu items={menu(entry)} />
    </span>
  </figure>)}</div>;
}

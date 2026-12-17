import { useRef, useState } from 'react';
import { t } from '../../i18n';
import type { StorageUsage } from '../../types';
import { createSpaceDirectory, joinPath, uploadSpaceFile } from './spaceFilesApi';
import { MB } from '../../constants/units';

interface SpaceUpload { id: number; name: string; state: 'waiting' | 'sending' | 'failed'; reason?: string }

let nextId = 0;

/** 上传队列：一个个传，失败的留在列表里写明原因，传好的交给文件列表显示。 */
export function useSpaceUploads({ space, path, usage, onStored }: {
  space: string; path: string; usage: StorageUsage | null; onStored: () => void;
}) {
  const [items, setItems] = useState<SpaceUpload[]>([]);
  const [stored, setStored] = useState<ReadonlySet<string>>(new Set());
  const [shortBytes, setShortBytes] = useState(0);
  const abort = useRef<AbortController | null>(null);
  const drop = (id: number) => setItems(value => value.filter(item => item.id !== id));
  const mark = (id: number, change: Partial<SpaceUpload>) => setItems(value => value.map(item => item.id === id ? { ...item, ...change } : item));

  async function upload(files: File[]) {
    const limit = usage?.file_limit_mb;
    const batch = files.map(file => ({ file, id: nextId++, name: file.webkitRelativePath || file.name }));
    const accepted = batch.filter(({ file }) => !limit || file.size <= limit * MB);
    if (usage?.quota_mb && usage.used_bytes !== null) {
      const left = Math.max(usage.quota_mb * MB - usage.used_bytes, 0);
      const short = accepted.reduce((sum, { file }) => sum + file.size, 0) - left;
      setShortBytes(Math.max(short, 0));
      if (short > 0) return;
    }
    setItems(value => [...value, ...batch.map(({ file, id, name }): SpaceUpload => limit && file.size > limit * MB
      ? { id, name, state: 'failed', reason: t('超过 {n} MB', { n: limit }) } : { id, name, state: 'waiting' })]);
    if (!accepted.length) return;
    if (!abort.current) setStored(new Set());
    const controller = abort.current ??= new AbortController();
    const made = new Set<string>();
    // 刷新文件列表最多一秒一次，传完再补一次，大文件夹不会每个文件都重新列一遍。
    let refreshedAt = 0, pending = false;
    for (const { file, id, name } of accepted) {
      if (controller.signal.aborted) break;
      mark(id, { state: 'sending' });
      try {
        const parts = name.split('/');
        for (let depth = 1; depth < parts.length; depth++) {
          const directory = joinPath(path, parts.slice(0, depth).join('/'));
          if (!made.has(directory)) { await createSpaceDirectory(space, directory); made.add(directory); }
        }
        await uploadSpaceFile(space, joinPath(path, name), file, controller.signal);
        drop(id);
        setStored(value => new Set(value).add(joinPath(path, parts[0])));
        pending = true;
        if (Date.now() - refreshedAt >= 1000) { refreshedAt = Date.now(); pending = false; onStored(); }
      } catch (error) {
        if (controller.signal.aborted) break;
        mark(id, { state: 'failed', reason: error instanceof Error ? error.message : String(error) });
      }
    }
    if (pending) onStored();
    if (abort.current === controller) abort.current = null;
  }

  function cancelAll() {
    abort.current?.abort();
    abort.current = null;
    setItems([]);
  }

  return { items, stored, shortBytes, upload, cancelAll, drop, clearShort: () => setShortBytes(0) };
}

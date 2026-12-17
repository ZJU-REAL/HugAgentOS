import { useState } from 'react';
import { message } from 'antd';
import { Download } from 'lucide-react';
import { Blank, FileGlyph, IconButton, Row, Section } from '../../ui';
import { fileTabId, useCanvasStore, type CanvasArtifact } from '../../../stores/canvasStore';
import { formatDateKey } from '../../../utils/date';
import { personalApi, errorText, type OutputPage, type PersonalOutput } from '../api';
import { when } from '../shared/when';
import { t } from '../../../i18n';
import { WEEK } from '../../../constants/units';

/** An output as the canvas takes it. */
function artifact(file: PersonalOutput): CanvasArtifact {
  return { file_id: file.id, name: file.name.split(/[\\/]/).pop() || file.name, url: file.url, mime_type: file.mime_type, size: file.size_bytes, origin: 'cloud' };
}

/** Files the agent made, newest first; a file opens in the canvas beside the conversation. */
export function OutputList({ page }: { page?: OutputPage }) {
  const [older, setOlder] = useState<PersonalOutput[]>([]);
  const [busy, setBusy] = useState(false);
  const activeTabId = useCanvasStore(s => (s.isOpen ? s.activeTabId : null));
  const openCanvas = useCanvasStore(s => s.openCanvas);
  const newest = page?.items || [];
  const items = [...newest, ...older.filter(item => !newest.some(file => file.id === item.id))];
  if (!items.length) return <Blank title={t('暂无文件')} />;
  async function more() {
    setBusy(true);
    try { const next = await personalApi.outputs(items[items.length - 1].id); setOlder(list => [...list, ...next.items]); }
    catch (exc) { message.error(errorText(exc)); } finally { setBusy(false); }
  }
  const now = Date.now();
  const today = formatDateKey(now);
  const group = (file: PersonalOutput) => formatDateKey(file.created_at) === today ? 0 : now - Date.parse(file.created_at) < WEEK ? 1 : 2;
  const left = (page?.total || 0) - items.length;
  return <>{[t('今天'), t('最近 7 天'), t('更早')].map((title, index) => {
    const files = items.filter(file => group(file) === index);
    return files.length > 0 && <Section key={title} title={title}>{files.map(file => {
      const target = artifact(file);
      return <Row key={file.id} icon={<FileGlyph name={target.name} />} title={target.name} selected={activeTabId === fileTabId(target)} onClick={() => openCanvas(target)} end={index ? when(file.created_at) : undefined}
        actions={<IconButton label={t('下载 {name}', { name: target.name })} icon={<Download />} href={file.url} download={target.name} />} />;
    })}</Section>;
  })}
  {left > 0 && <Row muted onClick={() => void more()} title={busy ? t('正在加载…') : t('加载更多（{n}）', { n: left })} />}</>;
}

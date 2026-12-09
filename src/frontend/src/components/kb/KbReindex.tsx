import { useState } from 'react';
import { Button, Modal, message } from 'antd';
import { reindexKBDocument } from '../../api';
import { t } from '../../i18n';
import type { KBDocument } from '../../types';
import { IndexingConfigFields } from './IndexingConfigFields';
import { useIndexingConfig } from './useIndexingConfig';

/** 重新读一份文档：默认直接重来，需要时再调分块。 */
export function KbReindex({ kbId, doc, onStarted, onClose }: { kbId: string; doc: KBDocument; onStarted: () => void; onClose: () => void }) {
  const { fields, config, chunkMethod } = useIndexingConfig();
  const [adjusting, setAdjusting] = useState(false);
  const [busy, setBusy] = useState(false);
  async function start() {
    setBusy(true);
    try {
      await reindexKBDocument(kbId, doc.id, config, chunkMethod);
      onStarted();
      onClose();
    } catch (error) { void message.error(error instanceof Error ? error.message : t('重新解析失败')); } finally { setBusy(false); }
  }
  return <Modal open centered width={440} title={t('重新解析“{name}”？', { name: doc.title || doc.id })} onCancel={onClose} footer={<>
    {!adjusting && <Button type="text" onClick={() => setAdjusting(true)}>{t('调整分块参数')}</Button>}
    <Button type="text" onClick={onClose}>{t('取消')}</Button>
    <Button type="primary" loading={busy} onClick={() => void start()}>{t('重新解析')}</Button>
  </>}>
    <p>{t('现有分块将被替换，手动修改的内容会丢失。')}</p>
    {adjusting && <IndexingConfigFields s={fields} />}
  </Modal>;
}

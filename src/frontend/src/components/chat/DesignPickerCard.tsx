import { useEffect, useState } from 'react';
import { Button, Image, message } from 'antd';
import { Maximize2 } from 'lucide-react';
import { useConversationChatId } from '../../hooks/useConversationChatId';
import { useUIStore } from '../../stores';
import { submitDesignPick } from '../../api';
import { AskCard, IconButton } from '../ui';
import { buildFileUrl } from '../../utils/constants';
import { t } from '../../i18n';

/**
 * 建站时从几个设计里选一个。后端 choose_design 的协程挂着等选择，
 * 走旁路 POST /file-confirm 唤醒，随后从原来的 SSE 流继续。
 */
export function DesignPickerCard() {
  const chatId = useConversationChatId();
  const info = useUIStore((s) => s.pendingDesignPick[chatId]);
  const setPending = useUIStore((s) => s.setPendingDesignPick);
  const [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [zoomed, setZoomed] = useState<number | null>(null);
  useEffect(() => { setSelected(null); setZoomed(null); }, [info?.confirmId]);
  if (!info) return null;

  const option = info.options.find((item) => item.id === selected) ?? info.options[0];
  const submit = async (optionId: string | null) => {
    if (busy) return;
    setBusy(true);
    try {
      const result = await submitDesignPick(chatId, info.confirmId, optionId);
      setPending(chatId, null);
      if (result.stale) {
        if (result.chat_interrupted) message.warning({ content: result.message || t('上次会话因服务端重启未完成，请重新发送您的消息'), duration: 6 });
        else message.info(t('选择已超时，助手已自动选择'));
      }
    } catch (error) {
      // 网络失败时留着卡片，可以再点一次。
      message.error(t('操作失败：{msg}', { msg: error instanceof Error ? error.message : String(error) }));
    } finally {
      setBusy(false);
    }
  };
  const src = (fileId: string) => `${buildFileUrl(fileId)}?inline=true`;

  return <AskCard title={info.question || t('请选择设计方案')} actions={<>
    <Button type="primary" loading={busy} onClick={() => { void submit(option.id); }}>{t('使用“{name}”', { name: option.title })}</Button>
    <Button type="text" disabled={busy} onClick={() => { void submit(null); }}>{t('由助手决定')}</Button>
  </>}>
    <div className="jx-designPicker" role="radiogroup" aria-label={t('设计方案选择')}>
      {info.options.map((item, index) => <div key={item.id} className={`jx-designPicker-option jx-revealHost${item.id === option.id ? ' is-on' : ''}`}>
        <button type="button" className="jx-designPicker-pick" role="radio" aria-checked={item.id === option.id} disabled={busy} title={item.brief} onClick={() => setSelected(item.id)}>
          <img src={src(item.imageFileId)} alt="" /><span>{item.title}</span>
        </button>
        <IconButton className="jx-reveal" label={t('放大')} icon={<Maximize2 />} onClick={() => setZoomed(index)} />
      </div>)}
    </div>
    <Image.PreviewGroup items={info.options.map((item) => src(item.imageFileId))}
      preview={{ open: zoomed !== null, current: zoomed ?? 0, onChange: setZoomed, onOpenChange: (open) => { if (!open) setZoomed(null); } }} />
  </AskCard>;
}

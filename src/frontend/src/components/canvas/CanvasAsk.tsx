import { useState } from 'react';
import { ArrowRight } from 'lucide-react';
import { useChatStreamingActions } from '../../hooks/chatStreamingContext';
import { useIsMobileViewport } from '../../hooks/useIsMobileViewport';
import { useChatStore } from '../../stores/chatStore';
import { useCanvasStore, type CanvasArtifact } from '../../stores/canvasStore';
import { t } from '../../i18n';
import { IconButton } from '../ui';
import { fileQuote, useCanvasChatId } from './selection/canvasChat';
import { useCanvasGuard } from './useCanvasGuard';

/**
 * While the canvas covers the conversation, its composer is out of reach: this asks for a
 * change to the open file (and page) and then brings the conversation back.
 */
export function CanvasAsk({ artifact, page }: { artifact: CanvasArtifact; page?: number }) {
  const [text, setText] = useState('');
  const isFullscreen = useCanvasStore(s => s.isFullscreen);
  const isMobile = useIsMobileViewport();
  const chatId = useCanvasChatId();
  const streaming = useChatStreamingActions();
  const sending = useChatStore(s => !!chatId && s.sendingChatIds.has(chatId));
  const guard = useCanvasGuard();
  if (!streaming || !chatId || !(isFullscreen || isMobile)) return null;
  const submit = () => {
    const message = text.trim();
    if (!message || sending) return;
    guard(() => {
      const locator = page ? t('第 {n} 页', { n: page }) : undefined;
      void streaming.send({ chatId, directMessage: message, invocationOverride: { quote: fileQuote(artifact, locator ? `${artifact.name} ${locator}` : artifact.name, locator) } });
      setText('');
      if (isMobile) useCanvasStore.getState().closeCanvas(); else useCanvasStore.getState().setCanvasFullscreen(false);
    }, isMobile ? 'all' : 'pane');
  };
  return <form className="jx-canvasAsk" onSubmit={event => { event.preventDefault(); submit(); }}>
    <input className="jx-canvasAsk-input" value={text} onChange={event => setText(event.target.value)} aria-label={t('输入修改要求')}
      placeholder={page && !isMobile ? t('输入本页修改要求') : t('输入修改要求')} />
    <IconButton htmlType="submit" label={t('发送')} icon={<ArrowRight />} disabled={!text.trim() || sending} className="jx-canvasAsk-send" />
  </form>;
}

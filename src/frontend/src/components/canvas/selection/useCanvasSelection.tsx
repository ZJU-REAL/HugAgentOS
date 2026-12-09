import { useMemo } from 'react';
import { t, tCtx } from '../../../i18n';
import type { CanvasArtifact } from '../../../stores/canvasStore';
import { useSelectionToolbar, type SelectionAction, type SelectionCompose, type SelectionSnapshot } from '../../common/selection/useSelectionToolbar';
import { fileQuote, quoteIntoChat, useCanvasChatId } from './canvasChat';
import { describeSelectionLocation } from './canvasLocator';

/**
 * Selection card for the DOM-rendered canvas previews (markdown, text, docx, pdf text
 * layer). Copy always works; quoting needs a chat beside the canvas and is hidden otherwise.
 * Iframe (HTML) and canvas-drawn (spreadsheet) previews never produce a DOM selection here.
 */
export function useCanvasSelection(artifact: CanvasArtifact | null) {
  const chatId = useCanvasChatId();
  const fileId = artifact?.file_id;
  const name = artifact?.name ?? '';
  const { actions, compose } = useMemo<{ actions: SelectionAction[]; compose?: SelectionCompose }>(() => {
    if (!chatId || !fileId) return { actions: [] };
    const quote = ({ text, range, container }: SelectionSnapshot, prompt?: string) => {
      quoteIntoChat(chatId, fileQuote({ file_id: fileId, name }, text, describeSelectionLocation(container, range)), prompt);
    };
    const quick = (key: string, label: string, prompt: string): SelectionAction => ({ key, label, icon: null, run: (selection) => quote(selection, prompt) });
    return {
      actions: [
        quick('explain', t('解释'), t('解释这段内容')),
        quick('translate', tCtx('selection', '翻译'), t('翻译这段内容：中文译成英文，其他语言译成中文')),
        quick('rewrite', t('改写'), t('改写这段内容，让表达更清晰流畅')),
      ],
      compose: { onSubmit: (selection, request) => quote(selection, request || undefined) },
    };
  }, [chatId, fileId, name]);
  return useSelectionToolbar({ actions, compose });
}

import { Editor } from '@tiptap/core';
import DOMPurify from 'dompurify';
import { closeHistory } from '@tiptap/pm/history';
import { DOMSerializer } from '@tiptap/pm/model';
import { composerExtensions } from './composerExtensions';
import { insertClipboardContent } from './composerClipboard';
import { CHAT_REFERENCE_MIME } from '../../constants/chat';

const editors = new WeakMap<HTMLElement, Editor>();
export function richEditor(element: HTMLElement): Editor | undefined { return editors.get(element); }

export function createRichEditor(element: HTMLElement, onUpdate: () => void): Editor {
  const editor = new Editor({
    element,
    // Clipboard parsing owns formatting; running paste rules again would double-parse it.
    enablePasteRules: false,
    extensions: composerExtensions(),
    editorProps: {
      attributes: { class: 'jx-composerEditor jx-richComposer', role: 'textbox', 'aria-multiline': 'true' },
      handlePaste(_view, event) {
        const data = event.clipboardData;
        if (!data) return false;
        // Images stay on the existing attachment path, handled by the composer.
        if (Array.from(data.files).some(file => file.type.startsWith('image/'))
          || Array.from(data.items).some(item => item.kind === 'file' && item.type.startsWith('image/'))) return false;
        event.preventDefault();
        insertClipboardContent(editor, data);
        return true;
      },
      // 侧边栏拖来的会话同时带着 text/plain（chat_id），由 InputArea 转成引用卡片；
      // 编辑器不能再把这段纯文本插进正文。返回 true 会阻止默认插入，事件仍冒泡到外层落区。
      handleDrop(_view, event) {
        return Array.from(event.dataTransfer?.types ?? []).includes(CHAT_REFERENCE_MIME);
      },
      handleDOMEvents: {
        copy(view, event) {
          const slice = view.state.selection.content();
          if (!event.clipboardData || view.state.selection.empty) return false;
          event.preventDefault();
          const json = { type: 'doc', content: slice.content.toJSON() };
          const fragment = DOMSerializer.fromSchema(view.state.schema).serializeFragment(slice.content);
          const wrapper = document.createElement('div');
          wrapper.append(fragment);
          wrapper.querySelectorAll('[data-chip]').forEach(node => node.remove());
          event.clipboardData.setData('text/plain', editor.markdown!.serialize(json));
          event.clipboardData.setData('text/html', DOMPurify.sanitize(wrapper.innerHTML));
          return true;
        },
      },
    },
    onUpdate,
  });
  editors.set(editor.view.dom, editor);
  return editor;
}
export function disposeRichEditor(editor: Editor) {
  editors.delete(editor.view.dom);
  editor.destroy();
}
export function insertRichChip(
  editor: Editor, chip: { chip: string; chipName: string; prefix: string; value: unknown; chipId?: string; prefixIcon?: string }, atStart = false,
) {
  const position = atStart ? 1 : editor.state.selection.from;
  const attrs = { chipId: '', prefixIcon: '', ...chip, class: 'jx-editorChip--' + chip.chip, value: JSON.stringify(chip.value) };
  editor.chain().insertContentAt(position, { type: 'invocationChip', attrs }).focus().run();
}
export function removeRichChips(editor: Editor, type: string): boolean {
  const positions: Array<{ from: number; to: number }> = [];
  editor.state.doc.descendants((node, pos) => {
    if (node.type.name === 'invocationChip' && node.attrs.chip === type) positions.push({ from: pos, to: pos + node.nodeSize });
  });
  if (!positions.length) return false;
  const transaction = editor.state.tr;
  positions.reverse().forEach(({ from, to }) => transaction.delete(from, to));
  editor.view.dispatch(closeHistory(transaction));
  return true;
}
export function removeRichQuery(editor: Editor, trigger: string) {
  const { $from, from } = editor.state.selection;
  const before = $from.parent.textBetween(0, $from.parentOffset, '', '\ufffc');
  const index = before.lastIndexOf(trigger);
  if (index < 0) return;
  editor.commands.deleteRange({ from: from - before.length + index, to: from });
}

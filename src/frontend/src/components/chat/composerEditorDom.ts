import { richEditor, insertRichChip, removeRichChips, removeRichQuery } from './composerRichText';

export function getEditorText(editor: HTMLElement): string {
  return richEditor(editor)?.getMarkdown() ?? '';
}
export function removeQueryAtCursor(editor: HTMLElement, trigger: string) {
  const rich = richEditor(editor);
  if (rich) removeRichQuery(rich, trigger);
}


export function insertChipAtCursor(
  editor: HTMLElement, prefix: string, name: string, cls: string,
  chipType?: string, chipId?: string, prefixIcon?: string, value?: unknown,
) {
  const rich = richEditor(editor);
  if (!rich) return;
  insertRichChip(rich, {
    chip: chipType || (prefix === '@' ? 'mention' : 'skill'), chipName: name,
    chipId: chipId || '', prefix, class: cls, prefixIcon: prefixIcon || '',
    value: JSON.stringify(value ?? { id: chipId, name }),
  });
}
export function insertChipAtStart(
  editor: HTMLElement, prefix: string, name: string, cls: string, chipType?: string, value?: unknown,
) {
  const rich = richEditor(editor);
  if (!rich) return;
  insertRichChip(rich, {
    chip: chipType || 'skill', chipName: name, chipId: '', prefix, class: cls,
    value: JSON.stringify(value), prefixIcon: '',
  }, true);
}
export function removeChipsOfType(editor: HTMLElement, type: string): boolean {
  const rich = richEditor(editor);
  return rich ? removeRichChips(rich, type) : false;
}

export function moveCaretToEnd(editor: HTMLElement) {
  richEditor(editor)?.commands.focus('end');
}

import { richEditor, insertRichChip, removeRichChips, removeRichQuery } from './composerRichText';

export function getEditorText(editor: HTMLElement): string {
  return richEditor(editor)?.getMarkdown() ?? '';
}
export function removeQueryAtCursor(editor: HTMLElement, trigger: string) {
  const rich = richEditor(editor);
  if (rich) removeRichQuery(rich, trigger);
}

export function insertChipAtCursor(
  editor: HTMLElement, chip: string, prefix: string, chipId: string, chipName: string, value: unknown, prefixIcon = '',
) {
  const rich = richEditor(editor);
  if (rich) insertRichChip(rich, { chip, chipName, chipId, prefix, prefixIcon, value });
}
export function removeChipsOfType(editor: HTMLElement, type: string): boolean {
  const rich = richEditor(editor);
  return rich ? removeRichChips(rich, type) : false;
}

export function moveCaretToEnd(editor: HTMLElement) {
  richEditor(editor)?.commands.focus('end');
}

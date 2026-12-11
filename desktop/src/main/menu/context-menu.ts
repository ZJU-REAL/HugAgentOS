// Electron shows no context menu by default; 1.0.x had the platform's default one. Rebuild the
// common subset: spelling suggestions, editable (undo … select all), selection copy, link, image.
import { app, clipboard, Menu, type BrowserWindow, type ContextMenuParams, type MenuItemConstructorOptions } from 'electron';
import { langOf, uiStrings } from '../strings/ui.ts';

type Labels = (typeof uiStrings.contextMenu)['zh'] | (typeof uiStrings.contextMenu)['en'];

export function contextMenuTemplate(params: Pick<ContextMenuParams, 'isEditable' | 'selectionText' | 'linkURL' | 'mediaType' | 'srcURL' | 'misspelledWord' | 'dictionarySuggestions' | 'editFlags'>, labels: Labels, actions: {
  replaceMisspelling(word: string): void;
  addToDictionary(word: string): void;
  copyImageAt(): void;
  saveImage(url: string): void;
}): MenuItemConstructorOptions[] {
  const items: MenuItemConstructorOptions[] = [];
  const sep = () => { if (items.length && items[items.length - 1]!.type !== 'separator') items.push({ type: 'separator' }); };
  if (params.isEditable && params.misspelledWord) {
    if (params.dictionarySuggestions.length) {
      for (const word of params.dictionarySuggestions) items.push({ label: word, click: () => actions.replaceMisspelling(word) });
    } else {
      items.push({ label: labels.noSuggestions, enabled: false });
    }
    items.push({ label: labels.addToDictionary, click: () => actions.addToDictionary(params.misspelledWord) });
    sep();
  }
  if (params.linkURL) {
    items.push({ label: labels.copyLink, click: () => clipboard.writeText(params.linkURL) });
    sep();
  }
  if (params.mediaType === 'image' && params.srcURL) {
    items.push({ label: labels.copyImage, click: () => actions.copyImageAt() });
    items.push({ label: labels.saveImageAs, click: () => actions.saveImage(params.srcURL) });
    sep();
  }
  const f = params.editFlags;
  if (params.isEditable) {
    items.push({ role: 'undo', label: labels.undo, enabled: f.canUndo });
    items.push({ role: 'redo', label: labels.redo, enabled: f.canRedo });
    sep();
    items.push({ role: 'cut', label: labels.cut, enabled: f.canCut });
    items.push({ role: 'copy', label: labels.copy, enabled: f.canCopy });
    items.push({ role: 'paste', label: labels.paste, enabled: f.canPaste });
    sep();
    items.push({ role: 'selectAll', label: labels.selectAll, enabled: f.canSelectAll });
  } else if (params.selectionText.trim()) {
    items.push({ role: 'copy', label: labels.copy, enabled: f.canCopy });
  }
  while (items.length && items[items.length - 1]!.type === 'separator') items.pop();
  return items;
}

export function installContextMenu(win: BrowserWindow): void {
  win.webContents.on('context-menu', (_event, params) => {
    const labels = uiStrings.contextMenu[langOf(app.getLocale())];
    const wc = win.webContents;
    const template = contextMenuTemplate(params, labels, {
      replaceMisspelling: (word) => wc.replaceMisspelling(word),
      addToDictionary: (word) => wc.session.addWordToSpellCheckerDictionary(word),
      copyImageAt: () => wc.copyImageAt(params.x, params.y),
      saveImage: (url) => wc.downloadURL(url),
    });
    if (template.length) Menu.buildFromTemplate(template).popup({ window: win });
  });
}

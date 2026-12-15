// User-visible strings of the ui area. `{name}`/`{version}`/`{error}` are filled by fmt().

export const uiStrings = {
  // windows
  quickAskTitle: '{brand} · 快速问答',
  newWindowFailed: '无法新建窗口：{error}',
  // update progress window
  updateWindowTitle: '{brand} 更新',
  updateProgressLoadFailed: '等待更新页面加载失败：{error}',
  // save-server navigation
  serverSaved: '服务器地址已保存，点击确定重启客户端生效。',
  // about dialog (Windows/Linux in-window menu)
  aboutTitle: '关于',
  aboutMessage: '{name} 桌面客户端\n当前版本：{version}',
  // macOS application menu
  menu: {
    settings: '设置…',
    checkUpdate: '检查更新…',
    file: '文件',
    newWindow: '新建窗口',
    newChat: '新建对话',
    runMode: '运行模式…',
    openFolder: '打开文件夹…',
    localServer: '本机服务…',
    edit: '编辑',
    view: '显示',
    reload: '重新加载',
    zoomIn: '放大',
    zoomOut: '缩小',
    zoomReset: '实际大小',
    window: '窗口',
    help: '帮助',
    website: '访问官网',
  },
  // Predefined macOS menu item labels (English, not localized).
  macPredefined: {
    about: 'About {name}',
    services: 'Services',
    hide: 'Hide {name}',
    hideOthers: 'Hide Others',
    showAll: 'Show All',
    quit: 'Quit {name}',
    undo: 'Undo',
    redo: 'Redo',
    cut: 'Cut',
    copy: 'Copy',
    paste: 'Paste',
    selectAll: 'Select All',
    fullscreen: 'Toggle Full Screen',
    minimize: 'Minimize',
    maximize: 'Maximize',
  },
  // tray
  tray: {
    show: '显示主窗口',
    newChat: '新建对话',
    checkUpdate: '检查更新…',
    askClose: '关闭时重新询问',
    quit: '退出',
  },
  // Default OK button of native message boxes, by system language.
  ok: { zh: '确定', en: 'OK' },
  // Leaving a page with unsaved edits, by system language.
  unsaved: {
    zh: { message: '这个页面有未保存的修改，离开后会丢失。', leave: '离开', stay: '留在此页' },
    en: { message: 'This page has unsaved changes that will be lost.', leave: 'Leave', stay: 'Stay' },
  },
  // Default context menu wording, by system language.
  contextMenu: {
    zh: {
      undo: '撤销', redo: '重做', cut: '剪切', copy: '复制', paste: '粘贴', selectAll: '全选',
      copyLink: '复制链接', copyImage: '复制图像', saveImageAs: '将图像另存为',
      noSuggestions: '无拼写建议', addToDictionary: '添加到字典',
    },
    en: {
      undo: 'Undo', redo: 'Redo', cut: 'Cut', copy: 'Copy', paste: 'Paste', selectAll: 'Select all',
      copyLink: 'Copy link', copyImage: 'Copy image', saveImageAs: 'Save image as',
      noSuggestions: 'No suggestions', addToDictionary: 'Add to dictionary',
    },
  },
  // Windows download flyout (Edge download flyout wording).
  downloads: {
    zh: {
      title: '下载', openFile: '打开文件', showInFolder: '在文件夹中显示', failed: '失败',
      cancelled: '已取消', remaining: '剩余', done: '已完成',
    },
    en: {
      title: 'Downloads', openFile: 'Open file', showInFolder: 'Show in folder', failed: 'Failed',
      cancelled: 'Canceled', remaining: 'left', done: 'Done',
    },
  },
  // Shell errors shown when startup itself fails.
  startupFailed: '启动失败：{error}',
  nativeModuleMissing: '无法加载桌面原生模块 {path}：{error}',
} as const;

/** Fill `{key}` placeholders. */
export function fmt(template: string, values: Record<string, string | number>): string {
  return template.replace(/\{(\w+)\}/g, (match, key: string) => (key in values ? String(values[key]) : match));
}

export type UiLang = 'zh' | 'en';
export function langOf(locale: string): UiLang {
  return locale.toLowerCase().startsWith('zh') ? 'zh' : 'en';
}

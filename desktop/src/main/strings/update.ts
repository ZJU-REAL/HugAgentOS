// User-visible strings of the update area.
export const updateStrings = {
  dialogTitle: (brand: string) => `${brand} 更新`,
  versionAvailable: (current: string, next: string) => `当前版本：${current}\n发现新版本：${next}`,
  versionNone: (current: string) => `当前版本：${current}\n当前平台暂无可用更新。`,
  busy: (current: string) => `当前版本：${current}\n正在检查或安装更新，请稍候。`,
  errorBody: (current: string, message: string) => `当前版本：${current}\n\n${message}`,
  askInstallStaged: '新版本已下载完成，是否现在安装？安装完成后应用会自动重启。',
  askDownload: '是否现在下载并更新？更新完成后应用会自动重启。',
  updateNow: '立即更新',
  later: '稍后',
  invalidEndpoint: (e: string) => `更新地址非法：${e}`,
  checkFailed: (e: string) => `检查更新失败：${e}`,
  stagingDirFailed: (e: string) => `无法准备更新目录：${e}`,
  progressWindowFailed: (e: string) => `无法打开更新进度卡片：${e}`,
  // The progress window could not be built (the page-load timeout text is ui.ts's).
  windowCreateFailed: (e: string) => `创建窗口失败：${e}`,
  // No usable updater configuration (public key).
  missingConfig: '缺少更新器配置',
  downloadFailed: (e: string) => `下载更新失败：${e}`,
  installFailed: (e: string) => `安装更新失败：${e}`,
  prefetchFailed: (e: string) => `后台预下载失败：${e}`,
  tooLarge: '更新包超过 8 GiB 上限',
  signatureFailed: (e: string) => `更新包签名校验失败：${e}`,
  busySource: '更新服务器繁忙，请稍后重试。',
  cancelled: '下载已取消。',
  incomplete: '更新包下载不完整',
  cannotResume: '发布源无法续传更新包',
} as const;

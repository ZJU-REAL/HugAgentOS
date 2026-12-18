// User-visible strings of the proxy area, unchanged from earlier releases.
export const proxyStrings = {
  /** Default reason when the local bridge is not synced yet. */
  localSyncPending: '正在同步本机身份、模型与技能，请同步完成后重试',
  /** Prefix of the 503 message for local routes. */
  localNotReadyPrefix: '本机执行面尚未就绪：',
  /** 504 body. */
  upstreamTimeout: '代理上游响应超时',
  /** 502 body prefix. */
  upstreamFailedPrefix: '代理上游失败: ',
  /** 502 body prefix when the response cannot be built. */
  responseBuildFailedPrefix: '构造响应失败: ',
  /** Workbench native dialog titles (English, kept verbatim). */
  workbenchOpenExternalTitle: 'Open external link',
  workbenchPickFileTitle: 'Select a file for this application',
  workbenchSaveFileTitle: 'Save application file',
} as const;

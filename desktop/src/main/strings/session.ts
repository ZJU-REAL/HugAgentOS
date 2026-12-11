// User-visible strings of the session area (config/, session/, hybrid/, net/).
// Wording is unchanged from earlier releases.
export const sessionStrings = {
  // brand
  defaultTagline: 'HugAgentOS AI 智能助手',

  // server.json / prefs.json
  configParseFailed: '[config] server.json 解析失败，回退默认配置',
  configSerializeFailed: (error: string) => `序列化失败: ${error}`,
  configWriteFailed: (error: string) => `写入 server.json 失败: ${error}`,
  pendingInstallerClearFailed: (error: string) => `清理安装器选择失败: ${error}`,
  prefsWriteFailed: (error: string) => `[prefs] 写入失败: ${error}`,

  // business-data directory
  dataDirMigrationFailed: (error: string) => `[local-server] 迁移本机数据目录失败，继续使用旧目录：${error}`,
  dataDirNoParent: (dir: string) => `目标目录没有父目录：${dir}`,
  dataDirCreateFailed: (dir: string, error: string) => `创建 ${dir} 失败：${error}`,
  dataDirReadFailed: (dir: string, error: string) => `读取 ${dir} 失败：${error}`,
  dataDirKeepsPreferred: (preferred: string, legacy: string) =>
    `[local-server] ${preferred} 已有数据，将其作为统一数据目录；旧目录 ${legacy} 保留为备份`,
  dataDirRemoveEmptyFailed: (dir: string, error: string) => `移除空目录 ${dir} 失败：${error}`,
  dataDirMoveFailed: (legacy: string, preferred: string, error: string) =>
    `无法把 ${legacy} 移到 ${preferred}：${error}`,

  // session token storage
  legacyAuthRemoveFailed: (error: string) => `[auth] 无法删除旧会话文件: ${error}`,
  credentialStoreUnavailable: (error: string) => `[auth] 系统凭据库不可用: ${error}`,
  credentialMigrationFailed: (error: string) => `[auth] 凭据迁移未能持久化，本次仅内存会话: ${error}`,
  credentialSaveFailed: (error: string) => `[auth] 系统凭据保存/清除失败（不会回落明文）: ${error}`,

  // session flows
  cloudLogoutHttp: (status: number) => `[auth] 云端退出 HTTP ${status}`,
  cloudLogoutUnreachable: '[auth] 云端退出暂不可达；本机身份已清除',
  loginStarting: '正在创建登录请求…',
  loginUnreachableFinal: '无法连接登录服务器，请检查网络后重新登录。',
  loginPendingConfirm: '请在浏览器核对账号和核对码，确认登录本桌面端。',
  loginBrowserOpenFailed: '浏览器未能打开，请点击重新打开。',
  loginWaitingBrowser: '等待浏览器确认登录…',
  loginCookieMismatch: '登录会话配置不匹配，请联系管理员。',
  loginSucceeded: '登录成功',
  loginCancelledOrEnded: '登录已取消或结束，请重新登录。',
  loginInvalidResponse: '登录响应无效，请重试。',

  // device login
  loginSecretFailed: '无法生成登录凭据',
  loginServerInvalid: '登录服务器地址无效',
  loginErrorUnreachable: '网络暂时不可用，正在重试…',
  loginErrorExpired: '登录请求已过期，请重新登录。',
  loginNotSupported: '服务器不支持此登录流程，或登录请求已失效',
  loginTooFrequent: '登录请求过于频繁，请稍后重试',
  loginServiceUnavailable: (status: string) => `登录服务暂时不可用（HTTP ${status}）`,
  loginResponseInvalidShort: '登录响应无效',
  loginResponseMissingData: '登录响应缺少结果',
  loginGrantInvalid: '登录请求响应无效',
  loginGrantParamsInvalid: '登录请求参数无效',

  // hybrid bridge
  hybridUserFetchFailed: '获取云端用户信息失败',
  hybridUserFetchRetryLog: '[hybrid] 获取云端用户信息失败，30 秒后重试',
  hybridRefreshFailedLog: (error: string) => `[hybrid] 本机执行能力刷新失败: ${error}`,
  hybridRestartedLog: '[hybrid] 本机服务已重启，立即重新下发桥接身份与模型',
  hybridReadinessRequestFailed: '读取本机能力同步进度失败',
  hybridReadinessHttp: (status: string) => `读取本机能力同步进度 HTTP ${status}`,
  hybridReadinessInvalid: '本机能力同步进度格式无效',
  hybridSecretWriteFailed: (error: string) => `[hybrid] 写入 bridge.secret 失败（继续用内存秘密）: ${error}`,
  hybridDeviceIdInvalid: 'device-id 文件无效，请恢复原设备身份',
  hybridDeviceIdSaveFailed: (error: string) => `无法保存设备身份: ${error}`,
  hybridClearBridgeFailed: (error: string) => `清除本机桥失败: ${error}`,
  hybridClearBridgeHttp: (status: string) => `清除本机桥 HTTP ${status}`,
  hybridTokenRequestFailed: (error: string) => `token 签发请求失败: ${error}`,
  hybridTokenHttp: (status: string) => `token 签发 HTTP ${status}`,
  hybridTokenParseFailed: (error: string) => `token 响应解析失败: ${error}`,
  hybridTokenMissing: 'token 响应缺 token 字段',
  hybridTokenTtlInvalid: 'token 响应有效期无效',
  hybridTokenDeviceMismatch: 'token 响应设备身份不匹配',
  hybridTokenEpochMissing: 'token 响应缺授权版本',
  hybridPushFailed: (error: string) => `桥配置推送失败: ${error}`,
  hybridPushHttp: (status: string) => `桥配置推送 HTTP ${status}`,
  hybridSessionChanged: '会话已变更',
  hybridModelsImportedLog: (providers: number, revision: string) =>
    `[hybrid] 模型拓扑已导入 providers=${providers} revision=${revision}`,
  hybridCloudBaseInvalid: (error: string) => `云端地址无效: ${error}`,
  hybridCloudBaseNotBase: '云端地址不能作为模型网关基址',
  hybridManifestNoProviders: '模型能力清单缺少 providers',
  hybridManifestNoRoles: '模型能力清单缺少 role_assignments',
  hybridManifestNonObject: '模型能力清单包含非对象 provider',
  hybridManifestEmptyProvider: '模型能力清单包含空 provider_id',
  hybridManifestRequestFailed: (error: string) => `模型能力清单请求失败: ${error}`,
  hybridManifestHttp: (status: string) => `模型能力清单 HTTP ${status}`,
  hybridManifestParseFailed: (error: string) => `模型能力清单解析失败: ${error}`,
  hybridManifestNoRevision: '模型能力清单缺少 revision',
  hybridImportFailed: (error: string) => `import 请求失败: ${error}`,
  hybridImportHttp: (status: string) => `import HTTP ${status}`,

  // net (http client)
  requestTimedOut: '请求超时',
} as const;

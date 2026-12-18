/**
 * 工作台（应用、站点、插件模块）的共享常量。
 */
// 工作台协议包的入口在求值时会用 ajv 编译 JSON schema（含 uri-js 约 140 KB），
// 所以启动路径上的代码直接从包读取的同一份 schema 文件里取协议版本。
import host from '@hugagent/workbench-protocol/schemas/host.json';
import { t } from '../i18n';

// ── 取值词表 ──

/** 工作台协议版本，取自 packages/workbench-protocol/schemas/host.json；单独放在这里，启动路径就不用加载 ajv（约 140 KB）。 消费方：workbench/PluginWorkspaceFrame、workbench/workspaceBridge。 */
export const PROTOCOL_VERSION: string = host.protocolVersion;

/** 工作台应用可申请的权限的显示名（i18n key）。 消费方：workbench/ActivityControls、workbench/activityApi。 */
export const PERMISSION_LABELS = { badge: '显示角标', notification: '发通知', background: '关掉后继续运行 15 分钟' } as const;

/** 站点数据表字段类型的显示名。 消费方：sites/ApplicationDataPanel、sites/DataTableModals。 */
export const FIELD_TYPES: Record<string, string> = {
  text: t('文本'), integer: t('整数'), number: t('小数'), boolean: t('是否'), date: t('日期'), json: 'JSON',
};

// ── 限制与超时 ──

/** 工作台应用经宿主读写文件的单文件上限。消费方：workbench/browserPlatform、workbench/platformAdapter。 */
export const PLATFORM_FILE_LIMIT = 8 * 1024 * 1024;

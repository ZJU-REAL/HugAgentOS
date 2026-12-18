/**
 * 换算单位与时区：字节、毫秒，以及界面统一使用的时区。各处的上限、时间窗都用这里的单位相乘，
 * 不要再在文件里写 `1024 * 1024`、`86_400_000`。
 */

// ── 取值词表 ──

// Backend timestamps are UTC; all application displays use this timezone.
// 消费方：automation/AutomationTaskSettings、edition-ee/console/dateRange、utils/date。
export const APP_TIMEZONE = 'Asia/Shanghai';

// ── 限制与超时 ──

/** 1 MiB 的字节数；消费方：上传上限与配额（kb/KbUpload、myspace/useSpaceUploads、myspace/SpaceFileBrowser）、
 *  utils/storageSize、utils/filePreviewSafety。 */
export const MB = 1024 * 1024;

/** 一天的毫秒数；消费方：config/billing、personal-agent/shared/when、personal-agent/tasks/taskState。 */
export const DAY = 24 * 3600 * 1000;

/** 一周的毫秒数；消费方：ontology/OntologyPacks、personal-agent/workspace/OutputList。 */
export const WEEK = 7 * DAY;

/**
 * 「推荐任务」示例卡片。
 *
 * 纯前端常量——后端没有推荐任务/模板的概念（`scheduled_tasks` 只存用户自己建的任务），
 * 点卡片走的是普通的创建流程：把这里的 prompt / cron / name 预填进新建任务弹窗，
 * 用户确认后照常 `POST /v1/automations`。所以增删示例不需要动后端。
 */
export interface AutomationPreset {
  id: string;
  /** 默认任务名：说明产出是什么，不带频率 */
  title: string;
  /** 每次到点执行的内容。只写一次要做什么，频率由 cron 决定，不要写「每天」「定时」 */
  prompt: string;
  /** 5 段式 cron，交给 cronToHumanReadable 渲染成「每天 09:00」这类文案 */
  cron: string;
}

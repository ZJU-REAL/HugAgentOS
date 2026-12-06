import {
  Bell, BookOpen, Bot, Calculator, Calendar, ChartColumn, Clock, Cloud, Code, Database, FileText, Flag, Folder, Globe, Image, Landmark, Languages,
  Lightbulb, Link, ListChecks, Lock, Mail, MapPin, Megaphone, MessageSquare, Pencil, Presentation, Receipt, Rocket, Scale, Search, Settings, Shield, ShieldCheck,
  SquareTerminal, Star, Table2, Tag, Target, Users, Waypoints, Workflow, Zap, type LucideIcon,
} from 'lucide-react';
import { t } from '../../i18n';

/** 能力的单色线条图标。key 与后端 skill_icon_service 的 CATEGORY_PRESET 一致，存成 `preset:<key>`。 */
export const GLYPHS: Record<string, { label: string; icon: LucideIcon }> = {
  doc: { label: t('文档'), icon: FileText }, pen: { label: t('写作'), icon: Pencil }, chart: { label: t('图表'), icon: ChartColumn },
  policy: { label: t('政务'), icon: Landmark }, megaphone: { label: t('营销'), icon: Megaphone }, scale: { label: t('法务'), icon: Scale },
  flow: { label: t('流程'), icon: Workflow }, code: { label: t('代码'), icon: Code }, data: { label: t('数据'), icon: Database },
  image: { label: t('图片'), icon: Image }, search: { label: t('检索'), icon: Search }, globe: { label: t('网络'), icon: Globe },
  mail: { label: t('邮件'), icon: Mail }, calendar: { label: t('日程'), icon: Calendar }, clock: { label: t('时间'), icon: Clock },
  tag: { label: t('标签'), icon: Tag }, folder: { label: t('文件夹'), icon: Folder }, cloud: { label: t('云端'), icon: Cloud },
  lock: { label: t('加密'), icon: Lock }, users: { label: t('用户'), icon: Users }, location: { label: t('位置'), icon: MapPin },
  bolt: { label: t('自动化'), icon: Zap }, star: { label: t('收藏'), icon: Star }, checklist: { label: t('清单'), icon: ListChecks },
  translate: { label: t('翻译'), icon: Languages }, table: { label: t('表格'), icon: Table2 }, calculator: { label: t('计算'), icon: Calculator },
  rocket: { label: t('增长'), icon: Rocket }, finance: { label: t('财务'), icon: Receipt }, book: { label: t('知识'), icon: BookOpen },
  target: { label: t('策略'), icon: Target }, shield: { label: t('安全'), icon: Shield }, mindmap: { label: t('脑图'), icon: Waypoints },
  robot: { label: t('智能'), icon: Bot }, idea: { label: t('创意'), icon: Lightbulb }, chat: { label: t('对话'), icon: MessageSquare },
  gear: { label: t('设置'), icon: Settings }, flag: { label: t('里程碑'), icon: Flag }, terminal: { label: t('命令行'), icon: SquareTerminal },
  link: { label: t('链接'), icon: Link }, shield_check: { label: t('合规'), icon: ShieldCheck }, bell: { label: t('通知'), icon: Bell }, slides: { label: t('演示文稿'), icon: Presentation },
};

/* dark-ok-begin: 每类能力的身份色（和改版前的技能图标一致），深浅两档的底色在 library.css 里用 color-mix 推导 */
export const GLYPH_COLORS: Record<string, string> = {doc:'#2F6BFF', pen:'#7C4DFF', scale:'#00897B', flow:'#1E88E5', image:'#E91E63', data:'#3949AB', policy:'#00838F', code:'#455A64', megaphone:'#F4511E', chart:'#2E7D32', finance:'#C62828', book:'#6D4C41', target:'#D81B60', shield:'#388E3C', mindmap:'#5E35B1', search:'#546E7A', robot:'#00ACC1', idea:'#F9A825', calendar:'#5C6BC0', mail:'#26A69A', chat:'#42A5F5', globe:'#29B6F6', gear:'#78909C', clock:'#8D6E63', tag:'#AB47BC', folder:'#FFA726', cloud:'#4FC3F7', lock:'#EF5350', users:'#66BB6A', location:'#EC407A', bolt:'#FBC02D', star:'#FFB300', checklist:'#43A047', translate:'#5E97F6', table:'#3F51B5', calculator:'#009688', rocket:'#FF7043', flag:'#C0392B', terminal:'#37474F', link:'#00ACC1', shield_check:'#1E88E5', bell:'#F57C00', slides:'#F4511E'};
/* dark-ok-end */

const KEYS = Object.keys(GLYPHS);

/** 内置图标库里的旧彩图按文件名对应到线条图标；`Frame 442…471` 依次对应上面的前 30 个。 */
const LIBRARY: Array<[RegExp, string]> = [
  [/internet|knowledge-search/, 'search'], [/database/, 'data'], [/browser/, 'globe'], [/automation|bolt/, 'clock'], [/email/, 'mail'],
  [/agent/, 'robot'], [/skill/, 'bolt'], [/plugin-manager/, 'link'], [/sites/, 'globe'], [/visualize|data/, 'chart'], [/security/, 'shield_check'],
  [/translator/, 'translate'], [/code-exec/, 'terminal'], [/code/, 'code'], [/lab/, 'idea'], [/plan|list/, 'checklist'], [/policy/, 'policy'],
  [/process/, 'flow'], [/qa/, 'chat'], [/report/, 'doc'], [/extract|material/, 'folder'], [/industry|company/, 'policy'], [/knowledge|learning/, 'book'],
  [/source/, 'globe'], [/format-painter/, 'pen'],
];

const WORDS: Array<[RegExp, string]> = [
  [/翻译|translat/i, 'translate'], [/邮件|邮箱|mail/i, 'mail'], [/excel|表格|工作簿/i, 'table'], [/财务|报销|发票|财税/i, 'finance'],
  [/合同|法务|法律|合规/i, 'scale'], [/脱敏|安全|审查|敏感/i, 'shield_check'], [/公文|写作|润色|文案|执行员/i, 'pen'], [/思维导图|脑图/i, 'mindmap'],
  [/流程|架构图/i, 'flow'], [/海报|设计|视觉|图片|配色|image/i, 'image'], [/ppt|演示|路演/i, 'slides'], [/数据分析|图表|看板|报告/i, 'chart'],
  [/政策|政务|产业/i, 'policy'], [/会议|日程|例会/i, 'calendar'], [/简历|招聘|人事/i, 'users'], [/代码|前端|研发|开发/i, 'code'],
  [/网站|网页|抓取/i, 'globe'], [/知识|论文|阅读|读书/i, 'book'], [/搜索|检索|查询|探索|选/i, 'search'], [/客服|问答|对话/i, 'chat'],
  [/定时|自动/i, 'clock'], [/word|pdf|文档|标书|markdown/i, 'doc'], [/清单|待办|审查员/i, 'checklist'],
];

const match = (rules: Array<[RegExp, string]>, text: string) => rules.find(([pattern]) => pattern.test(text))?.[1];

export function glyphKey(icon: string, name: string): string {
  if (icon.startsWith('preset:') && GLYPHS[icon.slice(7)]) return icon.slice(7);
  const frame = /Frame(?: |%20)(\d+)/.exec(icon);
  if (frame) return KEYS[(Number(frame[1]) - 442) % KEYS.length] ?? 'doc';
  const file = icon.startsWith('/home/') ? match(LIBRARY, icon.slice(icon.lastIndexOf('/') + 1)) : undefined;
  return file ?? match(WORDS, name) ?? 'doc';
}

/** 配置的是图片（图标库、第三方标志、上传的图）就照原样显示。 */
export const isImage = (icon: string) => /^(https?:|data:|blob:|\/)/.test(icon);

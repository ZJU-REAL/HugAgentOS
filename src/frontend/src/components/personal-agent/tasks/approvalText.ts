import { t } from '../../../i18n';
import type { PersonalTask } from '../api';

// The same words as the backend's IM notice (personal_agent/channels/im_actions.py).
const COMPUTER_ACTIONS: Record<string, string> = { click: '点击', double_click: '双击', right_click: '右键点击', move: '移动鼠标', type: '输入文字', set_value: '填写', key: '按键', hotkey: '按组合键', scroll: '滚动', open_browser: '打开网页', menu: '选择菜单' };
const SCROLL_WAYS: Record<string, string> = { up: '向上滚动', down: '向下滚动', left: '向左滚动', right: '向右滚动' };
/** Typed text a step shows; the backend's detail body carries all of it. */
const STEP_TEXT_CHARS = 80;

function clip(value: unknown, limit = STEP_TEXT_CHARS): string {
  const text = String(value).split(/\s+/).filter(Boolean).join(' ');
  return text.length <= limit ? text : text.slice(0, limit) + '…';
}

/** The steps of a computer action: a computer.steps action lists them, an old computer.action is one step. */
function computerSteps(value: Record<string, unknown>): Record<string, unknown>[] {
  if (value.kind === 'computer.steps') return Array.isArray(value.steps) ? value.steps.filter((step): step is Record<string, unknown> => !!step && typeof step === 'object') : [];
  const action = value.action;
  return action && typeof action === 'object' ? [action as Record<string, unknown>] : [];
}

/** One step in words: what it does, on which element or point, with which key, text, address or menu. */
function describeStep(step: Record<string, unknown>, targets?: Record<string, unknown>): string {
  const kind = String(step.type || '');
  let label = t(COMPUTER_ACTIONS[kind] || '电脑操作');
  if (kind === 'scroll') {
    const amount = typeof step.amount === 'number' ? step.amount : undefined;
    // Without a direction (pixels mode) the sign decides: positive scrolls up, as the drivers do.
    const way = SCROLL_WAYS[String(step.direction)] || (amount === undefined ? '滚动' : amount > 0 ? '向上滚动' : '向下滚动');
    label = amount ? t('{way} {n} 格', { way: t(way), n: Math.abs(amount) }) : t(way);
  }
  const parts: string[] = [];
  // The element as the read named it ("按钮「发送」"); its row number when the approval carries no name.
  const named = step.element && targets ? targets[String(step.element)] : undefined;
  if (typeof named === 'string' && named) parts.push(named);
  else if (step.element) parts.push(t('元素 #{n}', { n: String(step.element).split(':').pop() || '' }));
  else if (step.x !== undefined && step.y !== undefined) parts.push(t('坐标 ({x}, {y})', { x: String(step.x), y: String(step.y) }));
  if (step.text !== undefined && step.text !== null) parts.push('「' + clip(step.text) + '」');
  if (kind === 'key' && step.key) parts.push(String(step.key));
  if (kind === 'hotkey' && Array.isArray(step.keys)) parts.push(step.keys.map(String).join('+'));
  if (step.url) parts.push(clip(step.url, 200));
  if (kind === 'menu' && Array.isArray(step.path)) parts.push('「' + step.path.map(String).join(' > ') + '」');
  // A quoted part follows its word directly, as in the backend's notice: 输入文字「…」.
  return label + parts.map(part => (part.startsWith('「') ? part : ' ' + part)).join('');
}

/** What a decision card says: the question as its title, then everything the owner must be able to read before answering. */
export interface ApprovalText {
  title: string;
  ok: string;
  no: string;
  danger?: boolean;
  /** Something is off (for example the recipient is not who wrote the mail): shown in red. */
  warnings: string[];
  /** Where it happens, or the mail's subject. */
  lead?: string;
  steps: string[];
  /** Any other field of the action, as "label：value". */
  lines: string[];
  /** The whole text that would go out, never cut. */
  body: string;
  /** Sender and attachments, in small grey type beside the buttons. */
  foot?: string;
}

const unquote = (text = '') => text.replace(/^「([\s\S]*)」$/, '$1');

/**
 * The backend gives every field of the action as "label：value" (personal_agent/channels/im_actions.py, explain).
 * A field the title does not already say is always shown; a line without a label is a warning.
 */
export function approvalText(pending: NonNullable<PersonalTask['pending_approval']>): ApprovalText {
  const { action, detail } = pending;
  const fields = new Map<string, string>();
  const warnings: string[] = [];
  for (const line of detail?.lines || []) {
    const at = line.indexOf('：');
    if (at > 0 && at <= 8) fields.set(line.slice(0, at), line.slice(at + 1));
    else warnings.push(line);
  }
  const take = (label: string) => { const value = fields.get(label); fields.delete(label); return value; };
  const operation = take('操作');
  const rest = () => [...fields].map(([label, value]) => label + '：' + value);
  const base = { no: t('不允许'), ok: t('允许'), warnings, body: detail?.body || '' };

  if (action.kind === 'email.send') {
    const to = take('收件人') || String(action.to || '');
    const lead = take('主题') || String(action.subject || '');
    const files = take('附件');
    const from = take('发件邮箱');
    return { ...base, title: t('发邮件给 {to}？', { to }), ok: t('发送'), no: t('不发'), lead, steps: [], lines: rest(), body: detail ? base.body : String(action.body || ''),
      foot: [files && t('附 {files}', { files }), from && t('从 {from} 发', { from })].filter(Boolean).join('  ') };
  }
  if (action.kind === 'hugagent.session') {
    const args = (action.args || {}) as Record<string, unknown>;
    const chat = unquote(take('对话') || detail?.chat_title || '') || t('该会话');
    const name = unquote(take('新标题') || String(args.title || ''));
    const place = take('位置') || detail?.place || (action.target === 'cloud' ? t('云端') : t('本机'));
    const body = detail ? base.body : String(args.message || '');
    const text = ({
      'chat.create': { title: t('新建会话“{name}”？', { name }), ok: t('新建') },
      'chat.update': { title: name ? t('把“{chat}”改名为“{name}”？', { chat, name }) : t('修改会话“{chat}”？', { chat }), ok: t('重命名') },
      'chat.delete': { title: t('删除会话“{chat}”？', { chat }), ok: t('删除'), danger: true },
      'chat.send': { title: t('在“{chat}”里发这句话？', { chat }), ok: t('发送') },
      'run.steer': { title: t('向“{chat}”追加指令？', { chat }), ok: t('追加') },
      'run.cancel': { title: t('停止“{chat}”？', { chat }), ok: t('停止') },
    } as Record<string, { title: string; ok: string; danger?: boolean }>)[String(action.operation)]
      || { title: t('允许这个操作：{operation}？', { operation: operation || t('HugAgentOS 会话操作') }), ok: t('允许') };
    return { ...base, ...text, body, lead: action.operation === 'chat.delete' ? t('{place}，不能恢复', { place }) : place, steps: [], lines: rest() };
  }
  // A computer action, or a kind this version does not know: then the backend's own words are the title.
  const targets = action.targets && typeof action.targets === 'object' ? action.targets as Record<string, unknown> : undefined;
  const own = computerSteps(action).map(step => describeStep(step, targets));
  const device = take('设备') || (action.target === 'cloud' ? t('你的云电脑') : t('你的电脑'));
  const app = take('应用') || clip(action.app || '', 60);
  const window = take('窗口') || clip(action.title || '', 120) || (action.window === 'screen' ? t('整个屏幕') : '');
  const numbered = [...fields].filter(([label]) => /^第 \d+ 步$/.test(label));
  numbered.forEach(([label]) => fields.delete(label));
  const steps = numbered.length ? numbered.map(([, value]) => value) : own.length > 1 ? own : [];
  return { ...base, title: steps.length ? t('在{where}里操作 {n} 步？', { where: app ? ' ' + app + ' ' : device, n: steps.length }) : t('允许这个操作：{operation}？', { operation: operation || own[0] || t('电脑操作') }),
    lead: [device, app, window].filter(Boolean).join(' · '), steps, lines: rest() };
}

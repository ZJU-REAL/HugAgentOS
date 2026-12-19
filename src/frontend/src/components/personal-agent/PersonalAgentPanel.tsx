import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Button, Dropdown, message } from 'antd';
import { ChevronUp, LoaderCircle, PanelRight, Search, Settings, ListTodo, Check, ChevronDown, Shield, CalendarClock, Laptop, Mail } from 'lucide-react';
import { uploadFile } from '../../api';
import { SkeletonLines } from '../common/LoadState';
import { Blank, BrandLogo, FrameTop, IconButton } from '../ui';
import { PersonalSide, SideTabs, type SideTab } from './PersonalSide';
import { PersonalSettings, type SettingsTab } from './settings/PersonalSettings';
import { DecisionCard } from './tasks/DecisionCard';
import { decisionsOf } from './tasks/decisions';
import { useCanvasStore } from '../../stores/canvasStore';
import { registerCanvasRenderer } from '../canvas/customCanvasRegistry';
import { type PersonalTask, type ApprovalMode, personalApi, errorText, type ChannelType, type PersonalDevice, type PersonalMessage, type PersonalMonitor } from './api';
import { TaskCanvas } from './tasks/TaskCanvas';
import { taskTitle } from './tasks/taskState';
import { PersonalComposer, type ComposerFile } from './conversation/PersonalComposer';
import { PersonalMessageRow } from './conversation/PersonalMessageRow';
import { PersonalSearch } from './conversation/PersonalSearch';
import { useConversationFeed } from './conversation/useConversationFeed';
import { useConversationScroll } from './conversation/useConversationScroll';
import { usePersonalResultRead } from './conversation/usePersonalResultRead';
import { DeviceConversation } from './computer/DeviceSessions';
import { useCanLinkThisComputer } from './computer/useCanLinkThisComputer';
import { useDeviceSessions } from './computer/useDeviceSessions';
import { CHANNELS } from '../../constants/channels';
import { useAgentNameStore } from './shared/agentName';
import { t } from '../../i18n';
import './personal-agent.css';
import { DEFAULT_AGENT_NAME } from '../../constants/personalAgent';

interface ConversationDraft { text: string; attachments: ComposerFile[]; requestKey?: string }
type SaveDraft = (id: string, update: (draft: ConversationDraft) => ConversationDraft) => void;
const MAX_FILES = 10;
/** Below this width of the module the side panel lies over the conversation instead of beside it. */
const DOCK_WIDTH = 860;

/** What stays as it is while the owner moves between the agent's conversations. */
interface PanelView {
  tab: SideTab;
  docked: boolean;
  floating: boolean;
  settings?: SettingsTab;
  binding?: ChannelType;
  pairing: boolean;
  device?: PersonalDevice;
}

export function PersonalAgentPanel() {
  const [chatId, setChatId] = useState<string>();
  const [drafts, setDrafts] = useState<Record<string, ConversationDraft>>({});
  const saveDraft = useCallback<SaveDraft>((id, update) => setDrafts(previous => ({ ...previous, [id]: update(previous[id] || { text: '', attachments: [] }) })), []);
  const [view, setView] = useState<PanelView>({ tab: 'tasks', docked: true, floating: false, pairing: false });
  const change = useCallback((patch: Partial<PanelView>) => setView(previous => ({ ...previous, ...patch })), []);
  // The side panel keeps its last content while another conversation loads.
  const lastMonitor = useRef<PersonalMonitor | undefined>(undefined);
  const select = useCallback((id?: string) => { setChatId(id); change({ device: undefined, floating: false }); }, [change]);
  return <ConversationPanel key={chatId || 'main'} chatId={chatId} onSelectChat={select} drafts={drafts} saveDraft={saveDraft} view={view} change={change} lastMonitor={lastMonitor} />;
}

interface ConversationPanelProps {
  chatId?: string;
  onSelectChat: (id?: string) => void;
  drafts: Record<string, ConversationDraft>;
  saveDraft: SaveDraft;
  view: PanelView;
  change: (patch: Partial<PanelView>) => void;
  lastMonitor: { current: PersonalMonitor | undefined };
}

function ConversationPanel({ chatId, onSelectChat, drafts, saveDraft, view, change, lastMonitor }: ConversationPanelProps) {
  // What went wrong, and what would fix it: sending again, or reading again.
  const [problem, setProblem] = useState<{ text: string; retry?: 'send' | 'load' }>();
  const fail = useCallback((exc: unknown) => setProblem({ text: errorText(exc) }), []);
  const failedToLoad = useCallback((text: string) => setProblem({ text, retry: 'load' }), []);
  const { conversations, monitor: loaded, messages, older, loadingOlder, pollError, checkedAt, loading, refreshRef, history } = useConversationFeed(chatId, failedToLoad);
  useEffect(() => { if (loaded) lastMonitor.current = loaded; }, [loaded, lastMonitor]);
  const monitor = loaded || lastMonitor.current;
  const refresh = useCallback(() => refreshRef.current(), [refreshRef]);
  const agent = monitor?.agent;
  const name = agent?.config.name || DEFAULT_AGENT_NAME;
  // Navigation lists outside the panel follow a rename made here or by the agent.
  const setSharedName = useAgentNameStore(s => s.setName);
  useEffect(() => { if (agent) setSharedName(agent.config.name); }, [agent, agent?.config.name, setSharedName]);

  // What waits for the owner, one at a time. A question is answered in the composer, unless something else is being written there.
  const decisions = useMemo(() => decisionsOf(monitor?.tasks || [], monitor?.attention, checkedAt || Date.now()), [monitor, checkedAt]);
  const [currentKey, setCurrentKey] = useState<string>();
  const position = Math.max(0, decisions.findIndex(item => item.key === currentKey));
  const decision = decisions[position];
  const chatKey = chatId || 'main';
  const writing = !!(drafts[chatKey]?.text || drafts[chatKey]?.attachments.length);
  const [questionOpen, setQuestionOpen] = useState<{ key: string; open: boolean }>();
  const question = decision?.kind === 'question' ? decision : undefined;
  const answering = question && (questionOpen?.key === question.key ? questionOpen.open : !writing) ? question : undefined;

  // Draft ownership survives keyed conversation unmounts and late send responses.
  const draftKey = answering ? answering.key : chatKey;
  const saved = drafts[draftKey];
  const draft = saved?.text || '';
  const attachments = saved?.attachments || [];
  const [uploading, setUploading] = useState(false);
  const [sending, setSending] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  // Like a chat app, a reply shows only once it is complete; until then a typing line sits under the last message.
  // A heartbeat check usually ends quiet: it shows no typing line unless it writes an alert.
  const visible = messages.filter(row => !row.streaming);
  const typing = !!loaded?.turns?.some(turn => !turn.heartbeat) || messages.some(row => row.streaming && row.content.trim());
  // What was last sent shows at once and stays until the stored copy (or a reply after it) arrives: on the desktop
  // app that can be seconds after the send request returns. The two are never shown together.
  const [sent, setSent] = useState<{ key: string; text: string; afterSeq: number }>();
  const stored = sent && visible.find(row => row.role === 'user' && row.seq > sent.afterSeq && row.content.trim() === sent.text);
  const answered = sent && visible.some(row => row.role !== 'user' && row.seq > sent.afterSeq);
  const pendingRow: PersonalMessage | undefined = sent && !stored && !answered
    ? { id: 'pending:' + sent.key, seq: Number.MAX_SAFE_INTEGER, role: 'user', content: sent.text, work_item_ids: [], task_links: [] }
    : undefined;
  const scroll = useConversationScroll({ firstId: visible[0]?.id, hasOlder: older, loadingOlder, loadOlder: history });
  usePersonalResultRead(scroll.viewport, chatId ? [] : messages);
  const sessions = useDeviceSessions(view.device && 'device:' + view.device.id);

  // The side panel sits beside the conversation when the module is wide enough for both. Measured, not read from the
  // canvas store: the canvas keeps its width while it closes, and two columns would flash in the narrow pane.
  const [panel, setPanel] = useState<HTMLElement | null>(null);
  const [roomy, setRoomy] = useState(true);
  useEffect(() => {
    if (!panel) return;
    const observer = new ResizeObserver(([entry]) => setRoomy(entry.contentRect.width >= DOCK_WIDTH));
    observer.observe(panel);
    return () => observer.disconnect();
  }, [panel]);
  // Before the first message there are no tasks to show beside the composer.
  const fresh = !loading && !!loaded && !messages.length && !chatId && !pendingRow;
  const sideOpen = roomy ? view.docked && !(fresh && view.tab === 'tasks' && !monitor?.tasks.length) : view.floating;
  const setSideOpen = (open: boolean) => change(roomy ? { docked: open } : { floating: open });
  const showTab = (tab: SideTab, patch: Partial<PanelView> = {}) => change({ tab, ...(roomy ? { docked: true } : { floating: true }), ...patch });

  async function send() {
    if ((!draft.trim() && !attachments.length) || sending || uploading) return;
    const key = saved?.requestKey || crypto.randomUUID();
    const content = draft.trim() || t('请读取附件，并根据内容给出回复。');
    saveDraft(draftKey, previous => ({ ...previous, requestKey: key }));
    setSending(true);
    // Shown now, not when the request returns; the composer keeps the draft until it succeeds.
    setSent({ key, text: content, afterSeq: messages.reduce((max, row) => Math.max(max, row.seq), 0) });
    scroll.stickToBottom();
    try {
      const files = attachments.map(file => file.file_id);
      // The agent answers directly, or starts or changes background tasks itself; an answer goes to the task that asked.
      if (answering?.task) await personalApi.send(content, key, [answering.task.id], files, 'update', undefined, chatId);
      else await personalApi.send(content, key, [], files, 'auto', undefined, chatId);
      saveDraft(draftKey, previous => previous.requestKey === key ? { text: '', attachments: [] } : previous);
      setProblem(undefined);
      await refresh();
    } catch (exc) {
      // The draft is back in the composer, so the sent copy goes.
      setSent(previous => previous?.key === key ? undefined : previous);
      setProblem({ text: errorText(exc), retry: 'send' });
    }
    finally { setSending(false); }
  }
  async function attach(files: FileList) {
    if (!agent) return;
    if (attachments.length + files.length > MAX_FILES) { setProblem({ text: t('最多添加 {n} 个附件', { n: MAX_FILES }) }); return; }
    setUploading(true);
    try {
      const uploaded = await Promise.all(Array.from(files).map(file => uploadFile(file, chatId || agent.chat_id, undefined, { target: 'cloud', uploadKey: crypto.randomUUID() })));
      saveDraft(draftKey, previous => ({ ...previous, attachments: [...previous.attachments, ...uploaded], requestKey: undefined }));
      setProblem(undefined);
    } catch (exc) { fail(exc); }
    finally { setUploading(false); }
  }
  // New schedules are made by telling the agent: the sentence starts itself.
  const startSchedule = () => {
    change({ floating: false, device: undefined });
    if (question) setQuestionOpen({ key: question.key, open: false });
    saveDraft(chatKey, previous => previous.text ? previous : { ...previous, text: t('每天 8 点') });
    requestAnimationFrame(() => panel?.querySelector<HTMLTextAreaElement>('.pa-composer textarea')?.focus());
  };

  const canLink = useCanLinkThisComputer();
  const conversation = conversations.find(item => item.chat_id === chatId);
  const channel = CHANNELS.find(item => item.type === conversation?.channel_type);
  if (view.settings && monitor?.agent) return <PersonalSettings tab={view.settings} onTab={settings => change({ settings })} monitor={monitor} agent={monitor.agent} name={name}
    onClose={() => change({ settings: undefined })} onChange={refresh} onChannels={() => { change({ settings: undefined }); showTab('channels'); }} onTalk={() => { change({ settings: undefined }); onSelectChat(undefined); }} />;

  const crumbs = [view.device?.name, view.device && sessions.chat?.title, !view.device && chatId && (channel ? t(channel.label) + ' · ' : '') + (conversation?.title || t('渠道会话'))].filter(Boolean);
  const context: ReactNode = <>
    {pollError && <span role="status"><LoaderCircle className="pa-spin" />{pollError}</span>}
    {question && !answering && <button type="button" className="pa-bare pa-context-question" aria-label={t('展开提问')} onClick={() => setQuestionOpen({ key: question.key, open: true })}>
      <i className="pa-dot" /><b>{question.title}</b>{decisions.length > 1 && <small>{t('{current} / {total}', { current: position + 1, total: decisions.length })}</small>}<ChevronUp /></button>}
    {!answering && !question && channel && <span><BrandLogo name={channel.logo} size={16} />{t('回复将发送到{channel}', { channel: t(channel.label) })}</span>}
  </>;

  return <section ref={setPanel} className={'pa-panel' + (fresh ? ' is-new' : '')} aria-label="Personal Agent">
    <FrameTop mobileHeader>
      <span className="pa-title">{crumbs.length ? <button type="button" className="pa-bare" onClick={() => onSelectChat(undefined)}>{name}</button> : name}
        {crumbs.map((crumb, index) => <span key={index}><i>/</i>{crumb}</span>)}</span>
      {!fresh && <IconButton label={t('查找消息或任务')} icon={<Search />} onClick={() => setSearchOpen(true)} />}
      <IconButton label={t('设置')} icon={<Settings />} disabled={!agent} onClick={() => change({ settings: 'settings' })} />
      {roomy && sideOpen && <span className="pa-top-side"><SideTabs value={view.tab} attention={decisions.length > 0} onChange={tab => change({ tab })} /></span>}
      <IconButton label={sideOpen ? t('收起状态栏') : t('打开状态栏')} icon={<PanelRight />} active={sideOpen} className="pa-side-toggle" onClick={() => setSideOpen(!sideOpen)} />
    </FrameTop>
    <div className="pa-main">
      {view.device && sessions.chat ? <DeviceConversation key={sessions.chat.chat_id} sessions={sessions} />
        : !loading && !monitor && problem ? <div className="pa-unavailable"><Blank title={problem.text} action={<Button size="small" onClick={() => void refresh()}>{t('重新加载')}</Button>} /></div>
        /* The composer docks inside the scroller so its scrollbar runs down to the bottom of the panel. */
        : <div ref={scroll.setViewport} className="pa-messages" onScroll={scroll.onScroll}>
          <div ref={scroll.setContent} className="pa-messages-inner" role="log" aria-live="polite" aria-busy={loading}>
            {loading && <SkeletonLines rows={5} />}
            {!loading && older && <div ref={scroll.setTopSentinel} className="pa-older" aria-hidden={!loadingOlder}>
              {loadingOlder && <span role="status"><LoaderCircle className="pa-spin" />{t('更早的消息')}</span>}
            </div>}
            {visible.map(row => <PersonalMessageRow key={row.id} row={row} />)}
            {pendingRow && <PersonalMessageRow key={pendingRow.id} row={pendingRow} pending />}
            {typing && <div className="pa-typing" data-testid="pa-typing" role="status"><LoaderCircle className="pa-spin" />{t('正在回复')}</div>}
          </div>
          <div ref={scroll.setDock} className="pa-dock">
            {decision && (!question || answering) && <DecisionCard key={decision.key} decision={decision} position={position} total={decisions.length} onStep={next => setCurrentKey(decisions[next].key)}
              onCollapse={question && (() => setQuestionOpen({ key: question.key, open: false }))} onDone={refresh} onError={fail} onOpen={openTaskCanvas} />}
            <PersonalComposer label={t('发送给 Personal Agent')} placeholder={answering ? t('输入回答') : fresh ? t('给 {name} 安排任务，例如“每天 8 点列出未回复的邮件”', { name }) : t('给 {name} 安排任务', { name })}
              value={draft} onChange={text => saveDraft(draftKey, previous => ({ ...previous, text, requestKey: undefined }))} onSend={() => void send()} sending={sending}
              files={attachments} uploading={uploading} onAttach={files => void attach(files)}
              onRemoveFile={id => saveDraft(draftKey, previous => ({ ...previous, attachments: previous.attachments.filter(file => file.file_id !== id), requestKey: undefined }))}
              error={problem?.text} onRetry={problem?.retry && (() => { const again = problem.retry; setProblem(undefined); void (again === 'send' ? send() : refresh()); })}
              context={pollError || (question && !answering) || channel ? context : undefined}
              tools={<PersonalApprovalPill mode={agent?.config.approval_mode} onChange={refresh} />} />
            {fresh && <FirstUse emailConnected={monitor?.email_connected} canLink={canLink} onEmail={() => change({ settings: 'settings' })} onChannel={type => showTab('channels', { binding: type })}
              onComputer={() => showTab('computers', { pairing: true })} onSchedule={startSchedule} />}
          </div>
        </div>}
    </div>
    {sideOpen && <PersonalSide tab={view.tab} onTab={tab => change({ tab })} attention={decisions.length > 0} floating={!roomy} onClose={() => change({ floating: false })}
      monitor={monitor} name={name} conversations={conversations} selectedChatId={chatId} onSelectChat={onSelectChat} binding={view.binding} onBinding={binding => change({ binding })}
      pairing={view.pairing} onPairing={pairing => change({ pairing })} device={view.device} onDevice={device => change({ device })} sessions={sessions}
      onOpenTask={openTaskCanvas} onNewSchedule={startSchedule} onRefresh={refresh} onError={fail} />}
    <PersonalSearch open={searchOpen} mainChatId={agent?.chat_id} onClose={() => setSearchOpen(false)} onOpenTask={openTaskCanvas} onSelectChat={onSelectChat} />
  </section>;
}

const OFFERED: ChannelType[] = ['lark', 'dingtalk', 'wecom'];

interface FirstUseProps { emailConnected?: boolean; canLink: boolean; onEmail: () => void; onChannel: (type: ChannelType) => void; onComputer: () => void; onSchedule: () => void }

/** Before the first message: what is worth connecting, until it is connected. */
function FirstUse({ emailConnected, canLink, onEmail, onChannel, onComputer, onSchedule }: FirstUseProps) {
  const [bound, setBound] = useState<ChannelType[]>();
  useEffect(() => { personalApi.channels().then(bots => setBound(bots.map(bot => bot.channel_type))).catch(() => setBound([])); }, []);
  if (!bound) return null;
  const item = (key: string, icon: ReactNode, label: string, action: string, onClick: () => void) =>
    <div key={key}>{icon}<span>{label}</span><Button size="small" aria-label={action + label} onClick={onClick}>{action}</Button></div>;
  return <div className="pa-first">
    {!emailConnected && item('email', <Mail />, t('邮箱'), t('绑定'), onEmail)}
    {CHANNELS.filter(meta => OFFERED.includes(meta.type) && !bound.includes(meta.type)).map(meta => item(meta.type, <BrandLogo name={meta.logo} />, t(meta.label), t('绑定'), () => onChannel(meta.type)))}
    {canLink && item('computer', <Laptop />, t('这台电脑'), t('连接'), onComputer)}
    {item('schedule', <CalendarClock />, t('定时任务'), t('新建'), onSchedule)}
  </div>;
}

const MODES: { key: ApprovalMode; label: string; detail: string }[] = [
  { key: 'ask', label: '逐项确认', detail: '每一步都问' },
  { key: 'auto', label: '只问重要的', detail: '发邮件、删除会话仍会问' },
  { key: 'full', label: '全部允许', detail: '什么都不问' },
];

/** How much the agent asks before it acts; sits in the composer. */
function PersonalApprovalPill({ mode = 'ask', onChange }: { mode?: ApprovalMode; onChange: () => Promise<void> }) {
  const [saving, setSaving] = useState<ApprovalMode>();
  const current = MODES.find(item => item.key === mode) || MODES[0];
  async function apply(next: ApprovalMode) {
    if (next === mode || saving) return;
    setSaving(next);
    try { await personalApi.settings({ approval_mode: next }); await onChange(); }
    catch (exc) { message.error(errorText(exc)); }
    finally { setSaving(undefined); }
  }
  return <Dropdown trigger={['click']} placement="topRight" menu={{ items: MODES.map(item => ({
    key: item.key, onClick: () => void apply(item.key),
    label: <span className="pa-mode"><span>{t(item.label)}</span><small>{t(item.detail)}</small>
      {saving === item.key ? <LoaderCircle className="pa-spin" /> : mode === item.key && !saving && <Check />}</span>,
  })) }}>
    <Button type="text" size="small" className="pa-mode-button" aria-busy={!!saving} aria-label={t('操作权限：{label}，点击切换', { label: t(current.label) })}>
      <Shield /><span>{t(current.label)}</span><ChevronDown />
    </Button>
  </Dropdown>;
}

function openTaskCanvas(task: PersonalTask) {
  const renderer = 'personal-task:' + task.id;
  registerCanvasRenderer(renderer, { component: () => <TaskCanvas opened={task} />, icon: () => <ListTodo /> });
  useCanvasStore.getState().openCustom({ renderer, title: taskTitle(task).slice(0, 60) });
}

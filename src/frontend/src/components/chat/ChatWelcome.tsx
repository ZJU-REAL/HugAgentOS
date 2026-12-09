import { Button } from 'antd';
import { RefreshCw } from 'lucide-react';
import { ChatSlot } from '../../customization/ChatCustomization';
import { usePublicChat } from '../../public-chat/PublicChatContext';
import { useChatStore } from '../../stores/chatStore';
import { chatDraftKey, readComposer } from '../../stores/composerStore';
import { useCatalogStore } from '../../stores/catalogStore';
import { useProjectStore } from '../../stores/projectStore';
import { IconButton } from '../ui';
import { t } from '../../i18n';
import type { ChatAreaProps } from './ChatArea';
import type { useChatWelcome } from './useChatWelcome';
import { InputArea } from './InputArea';
import { ChatAttention } from './ChatAttention';
import { EvaluationReminder } from './EvaluationReminder';
import { AgentIcon } from '../agent/AgentIcon';
import ProjectConversationHistory from '../projects/ProjectConversationHistory';

type ComposerProps = Pick<ChatAreaProps, 'send' | 'abort' | 'activateQueuedMessage' | 'discardQueuedMessage' | 'continueLoop' | 'handleFileSelect' | 'removeFile' | 'inputRef' | 'fileInputRef'>;

/** 新对话：输入框、等你处理的事、可以问的问题。标题和标志只在管理员设置后出现。 */
export function ChatWelcome({ view, shareAccessLevel, ...composer }: ComposerProps & {
  view: ReturnType<typeof useChatWelcome>;
  shareAccessLevel: 'admin' | 'edit' | 'read' | null;
}) {
  const publicChat = usePublicChat();
  const project = useProjectStore((s) => s.currentProject);
  const {
    overviewProjectId, isAgentChat, isSiteChat, inputPlaceholder, suggestedQuestions, visibleHomepageSuggestions,
    personalSuggestions, suggestionsPending, suggestionPageCount, setSuggestionPage, pluginShortcuts, cfgDisclaimer, hero,
  } = view;
  const isHome = !overviewProjectId && !isAgentChat && !isSiteChat;
  const ask = (prompt: string) => {
    readComposer(chatDraftKey(useChatStore.getState().currentChatId)).setInput(prompt);
    composer.inputRef.current?.focus();
  };
  const suggestion = (key: string, label: string, prompt: string) => (
    <button key={key} type="button" className="jx-homeRow jx-homeSuggestion" title={label} onClick={() => ask(prompt)}><span>{label}</span></button>
  );
  const input = shareAccessLevel === 'read'
    ? <div className="jx-chatShareReadonly">{t('仅可查看')}</div>
    : <ChatSlot name="composer"><InputArea {...composer} placeholder={inputPlaceholder} disableMention={isAgentChat} /></ChatSlot>;
  // 对话链接页：中间说清楚这是哪个智能体，输入框放在底部
  if (publicChat) return <div className="jx-emptyPage jx-emptyPage--public">
    <div className="jx-publicIntro">
      {publicChat.kind === 'agents' && <AgentIcon agent={{ agent_id: publicChat.id, name: publicChat.name, avatar: null }} size={48} />}
      <h1>{publicChat.name}</h1>
      {publicChat.welcome_message?.trim() && <p>{publicChat.welcome_message}</p>}
      {suggestedQuestions.length > 0 && <div className="jx-homeGrid">{suggestedQuestions.map((prompt) => suggestion(prompt, prompt, prompt))}</div>}
    </div>
    <div className="jx-homeInput jx-composer jx-publicComposer">{input}</div>
  </div>;
  return <div className={`jx-emptyPage${overviewProjectId ? '' : ' jx-emptyPage--main'}`}>
    {isSiteChat && <Button type="text" className="jx-siteLink" onClick={() => useCatalogStore.getState().setPanel('sites')}>{t('我的站点')}</Button>}
    <div className="jx-emptyCenter">
      {isHome && (hero.logo || hero.title) && <header className={`jx-homeHero${hero.logo && hero.title && hero.logoPosition === 'left' ? ' jx-homeHero--left' : ''}`}>
        {hero.logo && <img src={hero.logo} alt="" />}
        {hero.title && <h1>{t(hero.title)}</h1>}
      </header>}
      <div className="jx-homeInput jx-composer">
        {input}
      </div>

      {overviewProjectId && project?.project_id === overviewProjectId && <ProjectConversationHistory key={overviewProjectId} project={project} />}

      {isHome && <ChatAttention />}

      {isAgentChat && suggestedQuestions.length > 0 && <section className="jx-homeSection">
        <div className="jx-homeGrid">{suggestedQuestions.map((prompt) => suggestion(prompt, prompt, prompt))}</div>
      </section>}

      {isHome && (visibleHomepageSuggestions.length > 0 || pluginShortcuts.length > 0) && (
        <section className={`jx-homeSection jx-homeSuggestions${suggestionsPending ? ' jx-homeSuggestions--pending' : ''}`}>
          <h2>{t('推荐问题')}{suggestionPageCount > 1 && <IconButton label={t('换一批')} icon={<RefreshCw />} className="jx-homeSuggestionRefresh"
            onClick={() => setSuggestionPage((page) => (page + 1) % suggestionPageCount)} />}</h2>
          <div className="jx-homeGrid">
            {visibleHomepageSuggestions.map((prompt) => suggestion(prompt, personalSuggestions ? prompt : t(prompt), prompt))}
            {pluginShortcuts.map((shortcut) => suggestion(shortcut.id, t(shortcut.label), shortcut.prompt))}
          </div>
        </section>
      )}
    </div>
    {!isAgentChat && cfgDisclaimer.trim() && <div className="jx-aiDisclaimer">{cfgDisclaimer}</div>}
    <EvaluationReminder placement="welcome" />
  </div>;
}

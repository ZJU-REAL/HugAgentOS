import { usePublicChat } from '../../public-chat/PublicChatContext';
import { useEffect, useMemo, useState } from 'react';
import { useEditionStore, usePluginUiStore } from '../../stores';
import { resolveText } from '../../plugin-ui';
import { useAgentStore } from '../../stores/agentStore';
import { useAuthStore } from '../../stores/authStore';
import { useHomeSuggestionsStore } from '../../stores/homeSuggestionsStore';
import { usePageConfig, usePageConfigAll } from '../../hooks/usePageConfig';
import { homeHero } from '../../utils/pageConfigDefaults';
import { projectOverviewId } from '../../stores/chatStore';
import { t } from '../../i18n';
import type { ChatItem } from '../../types';
import { DEFAULT_PAGE_CONFIG } from '../../constants/pageConfig';

const DEFAULT_PLACEHOLDER = DEFAULT_PAGE_CONFIG.texts.input_placeholder;
const HOME_SUGGESTIONS_PER_PAGE = 4;

export function useChatWelcome(chat: ChatItem | undefined) {
  const publicChat = usePublicChat();
  const [page, setPage] = useState<{ questions?: string[]; show?: boolean; index: number }>({ index: 0 });
  const isCE = useEditionStore((s) => s.edition === 'ce');
  const pluginContributions = usePluginUiStore((s) => s.items);
  // 首页快捷入口只保留插件贡献的入口（管理端配置项已下线，场景引导统一走首页建议问题）。
  const pluginShortcuts = useMemo(() => {
    if (isCE) return [];
    return pluginContributions
      .flatMap((item) => item.contributes.shortcuts || [])
      .filter((shortcut) => !!shortcut.prompt)
      .map((shortcut) => ({
        id: shortcut.id,
        label: resolveText(shortcut.label, shortcut.id),
        icon: shortcut.icon || '',
        prompt: resolveText(shortcut.prompt!),
      }));
  }, [isCE, pluginContributions]);

  // ── Resolve sub-agent details for welcome page ──
  const { agents } = useAgentStore();
  const agentDetail = useMemo(() => {
    const aid = chat?.agentId;
    if (!aid) return null;
    return agents.find((a) => a.agent_id === aid) || null;
  }, [chat?.agentId, agents]);

  // ── Page config default values ──
  const hero = homeHero(usePageConfigAll());
  const cfgDisclaimer = usePageConfig('branding.disclaimer', '');
  const cfgInputPlaceholder = usePageConfig('texts.input_placeholder', DEFAULT_PLACEHOLDER);
  const showHomepageSuggestions = usePageConfig('homepage.show_suggestions', true);
  const configuredHomepageSuggestions = usePageConfig<string[]>('homepage.suggested_questions', []);
  const aiSuggestions = usePageConfig('homepage.ai_suggestions', false);

  // ── Personal questions: the signed-in user's own, else the configured list ──
  const userId = useAuthStore((s) => s.authUser?.user_id);
  const personalFor = !publicChat && showHomepageSuggestions && aiSuggestions ? userId : undefined;
  const ownSuggestions = useHomeSuggestionsStore((s) => (s.userId === personalFor ? s.questions : undefined));
  const suggestionsPending = useHomeSuggestionsStore((s) => !!personalFor && !(s.userId === personalFor && s.settled));
  const isHomepage = !chat?.agentId && !chat?.siteChat && !chat?.messages.length;
  const chatId = chat?.id;
  useEffect(() => {
    if (personalFor && isHomepage) useHomeSuggestionsStore.getState().visit(personalFor);
  }, [personalFor, isHomepage, chatId]);
  const personalSuggestions = !!personalFor && !!ownSuggestions?.length;
  const sourceSuggestions = personalSuggestions && ownSuggestions ? ownSuggestions : configuredHomepageSuggestions;

  const suggestionPage = page.questions === sourceSuggestions && page.show === showHomepageSuggestions ? page.index : 0;
  const setSuggestionPage = (update: (value: number) => number) => setPage({
    questions: sourceSuggestions, show: showHomepageSuggestions, index: update(suggestionPage),
  });
  const homepageSuggestions = useMemo(
    () => showHomepageSuggestions
      ? sourceSuggestions.filter((prompt) => typeof prompt === 'string' && prompt.trim())
      : [],
    [sourceSuggestions, showHomepageSuggestions],
  );
  const suggestionPageCount = Math.max(
    1,
    Math.ceil(homepageSuggestions.length / HOME_SUGGESTIONS_PER_PAGE),
  );
  const visibleHomepageSuggestions = useMemo(() => {
    const start = (suggestionPage % suggestionPageCount) * HOME_SUGGESTIONS_PER_PAGE;
    return homepageSuggestions.slice(start, start + HOME_SUGGESTIONS_PER_PAGE);
  }, [homepageSuggestions, suggestionPage, suggestionPageCount]);

  const isAgentChat = !!(chat?.agentId);
  const isSiteChat = !!chat?.siteChat;
  const suggestedQuestions = isAgentChat ? (agentDetail?.suggested_questions || []) : [];
  // 后台改过占位文字就用后台的，没改过用默认的短句。
  const inputPlaceholder = isSiteChat ? t('描述你想要的网站')
    : isAgentChat ? t('向{name}提问...', { name: chat.agentName || t('智能体') })
      : cfgInputPlaceholder !== DEFAULT_PLACEHOLDER ? cfgInputPlaceholder
        : chat?.messages.length ? t('继续提问') : t('输入问题或需求');

  if (publicChat) return {
    overviewProjectId: undefined, isAgentChat: true, isSiteChat: false,
    inputPlaceholder: t('向{name}提问...', { name: publicChat.name }),
    suggestedQuestions: publicChat.suggested_questions, visibleHomepageSuggestions: [], personalSuggestions, suggestionsPending,
    suggestionPageCount: 1, setSuggestionPage, pluginShortcuts: [], cfgDisclaimer: '', hero,
  };
  return { overviewProjectId: projectOverviewId(chat), isAgentChat, isSiteChat, inputPlaceholder, suggestedQuestions, visibleHomepageSuggestions, personalSuggestions, suggestionsPending, suggestionPageCount, setSuggestionPage, pluginShortcuts, cfgDisclaimer, hero };
}

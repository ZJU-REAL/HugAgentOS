import { useCallback, useEffect, useRef, useState } from 'react';
import { listChannelBots, testChannelBot, type ChannelBot } from '../../../api';
import { personalApi, errorText, type PersonalChannel } from '../api';
import { subscribePersonalChanges } from '../shared/liveFeed';
import { t } from '../../../i18n';

/** The change-feed topic for the owner's channel bots (personal_agent/conversation/live.py). */
const CHANNELS_TOPIC = 'channels';

/**
 * The owner's bots and how each one is doing. Every bot's connection is checked with its IM platform when the list
 * opens and when the page is shown again; in between, the change feed says when a bot or its allowed accounts changed.
 * Nothing polls.
 */
export function useChannels() {
  const [bots, setBots] = useState<PersonalChannel[]>();
  const [details, setDetails] = useState<ChannelBot[]>([]);
  const [failures, setFailures] = useState<Record<string, string>>({});
  const [checkError, setCheckError] = useState('');
  const [checking, setChecking] = useState(false);
  const revision = useRef(0);

  const refresh = useCallback(async (validate = false) => {
    const current = ++revision.current;
    setChecking(true);
    try {
      let items = await listChannelBots({ mainOnly: true });
      let checked: Record<string, string> | undefined;
      if (validate) {
        const enabled = items.filter(bot => bot.enabled && bot.device_online !== false);
        const results = await Promise.allSettled(enabled.map(bot => testChannelBot(bot.channel_id)));
        checked = {};
        results.forEach((result, index) => {
          if (result.status === 'rejected') checked![enabled[index].channel_id] = errorText(result.reason);
          else if (!result.value.ok) checked![enabled[index].channel_id] = t('绑定失败');
        });
        items = await listChannelBots({ mainOnly: true });
      }
      const channels = await personalApi.channels();
      if (current !== revision.current) return;
      setDetails(items); setBots(channels);
      if (checked) setFailures(checked);
      setCheckError('');
    } catch (exc) { if (current === revision.current) setCheckError(errorText(exc)); }
    finally { if (current === revision.current) setChecking(false); }
  }, []);

  useEffect(() => {
    // The stored state shows at once; the platform checks take longer.
    void personalApi.channels().then(items => setBots(known => known ?? items)).catch(() => undefined);
    // One read at a time, in order: a later read would otherwise discard a platform check still in flight.
    let chain = refresh(true);
    const next = (validate: boolean) => { chain = chain.then(() => refresh(validate)); };
    const unsubscribe = subscribePersonalChanges(signal => {
      // A bot's own row carries the channels topic; allowed accounts live in the agent's settings,
      // which change without a topic.
      if (signal.type === 'ready' || (signal.type === 'changed' && (!signal.topics.length || signal.topics.includes(CHANNELS_TOPIC)))) next(false);
    });
    const shown = () => { if (document.visibilityState === 'visible') next(true); };
    document.addEventListener('visibilitychange', shown);
    return () => { unsubscribe(); revision.current += 1; document.removeEventListener('visibilitychange', shown); };
  }, [refresh]);

  /** Why a bot cannot be used now; empty when it is healthy. */
  const problem = (bot: PersonalChannel): string => {
    const detail = details.find(item => item.channel_id === bot.channel_id);
    if (!bot.enabled) return '';
    if (detail?.device_online === false) return t('电脑离线');
    if (failures[bot.channel_id]) return failures[bot.channel_id];
    if (bot.status === 'error') return detail?.last_error || t('绑定失败');
    return bot.status === 'disconnected' ? t('连接已断开') : '';
  };
  return { bots, setBots, problem, checkError, checking, refresh };
}

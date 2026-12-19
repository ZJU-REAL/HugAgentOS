import type { WeixinBindStart, WeixinBindStatus } from '../../api';
import { t } from '../../i18n';
import { INITIAL_WEIXIN_BINDING } from '../../constants/channels';

export interface WeixinBindingState {
  open: boolean; phase: 'idle' | 'loading' | 'waiting' | 'scanned' | 'error' | 'expired'; image: string; tip: string;
}

export function createWeixinBindingFlow(actions: {
  start: () => Promise<WeixinBindStart>; poll: (bindId: string) => Promise<WeixinBindStatus>;
  onChange: (state: WeixinBindingState) => void; onConfirmed: (channelId: string) => Promise<void>;
}) {
  let attempt = 0, active = false, state = INITIAL_WEIXIN_BINDING;
  let pollTimer: ReturnType<typeof setTimeout> | undefined, expiryTimer: ReturnType<typeof setTimeout> | undefined;

  const clearTimers = () => { clearTimeout(pollTimer); clearTimeout(expiryTimer); pollTimer = expiryTimer = undefined; };
  const publish = (patch: Partial<WeixinBindingState>) => { state = { ...state, ...patch }; actions.onChange(state); };
  const current = (id: number) => active && id === attempt;
  const finish = (phase: 'error' | 'expired', tip: string) => { active = false; clearTimers(); publish({ phase, tip }); };
  const close = () => { active = false; attempt += 1; clearTimers(); publish(INITIAL_WEIXIN_BINDING); };

  const poll = async (id: number, bindId: string) => {
    if (!current(id)) return;
    try {
      const res = await actions.poll(bindId);
      if (!current(id)) return;
      if (res.status === 'confirmed') {
        if (!res.channel_id) throw new Error(t('绑定失败，请重试'));
        close(); await actions.onConfirmed(res.channel_id); return;
      }
      if (res.status === 'expired') { finish('expired', t('二维码已过期，请重试')); return; }
      if (res.status !== 'waiting' && res.status !== 'scanned') throw new Error(t('绑定失败，请重试'));
      publish({ phase: res.status, tip: res.status === 'scanned' ? t('已扫描，请在手机上确认') : t('请用微信扫描二维码并确认登录') });
      pollTimer = setTimeout(() => void poll(id, bindId), 2000);
    } catch (err) { if (current(id)) finish('error', (err as Error)?.message || t('绑定失败，请重试')); }
  };

  const start = async () => {
    clearTimers();
    const id = ++attempt; active = true;
    publish({ open: true, phase: 'loading', image: '', tip: t('正在获取二维码') });
    expiryTimer = setTimeout(() => { if (current(id)) finish('expired', t('二维码已过期，请重试')); }, 300_000);
    try {
      const res = await actions.start();
      if (!current(id)) return;
      if (!res?.bind_id || !res.qrcode_img) throw new Error(t('获取二维码失败'));
      publish({ phase: 'waiting', image: res.qrcode_img, tip: t('请用微信扫描二维码并确认登录') });
      pollTimer = setTimeout(() => void poll(id, res.bind_id), 2000);
    } catch (err) { if (current(id)) finish('error', (err as Error)?.message || t('获取二维码失败')); }
  };

  return { start, close, dispose: () => { active = false; attempt += 1; clearTimers(); } };
}

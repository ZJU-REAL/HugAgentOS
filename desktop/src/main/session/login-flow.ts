// Device login: create a device-bound request, open the browser, poll until
// the cloud delivers the session, then persist it, start the hybrid bridge and enter the app.
import { performance } from 'node:perf_hooks';
import { setTimeout as delay } from 'node:timers/promises';
import { retryTransient } from '../net/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { errorText } from '../util/errors.ts';
import { isCookieName } from './cookie.ts';
import { action, begin, browserUrl, LoginError, newSecret, type Attempt, type Grant } from './device-login.ts';
import type { FlowContext } from './flows.ts';

const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value));

async function openBrowser(ctx: FlowContext, grant: Grant): Promise<boolean> {
  let url: string;
  try {
    url = browserUrl(ctx.serverBase, grant, ctx.scheme);
  } catch {
    return true; // An invalid base opens nothing and reports nothing.
  }
  try {
    await ctx.shell.openExternal(url);
    return true;
  } catch {
    return false;
  }
}

export async function startDeviceLogin(ctx: FlowContext): Promise<void> {
  const { session, deviceLogin: login, http } = ctx;
  const requestedGeneration = login.generation();
  const releaseStart = await login.startLock.lock();
  let startHeld = true;
  const dropStart = () => {
    if (startHeld) {
      startHeld = false;
      releaseStart();
    }
  };
  try {
    if (login.generation() !== requestedGeneration) return;
    const existing = login.attempt;
    if (existing && login.matches(existing) && session.epoch.matches(existing.epoch)) {
      await openBrowser(ctx, existing.grant);
      return;
    }
    login.invalidate();
    const generation = login.generation();
    const epoch = session.epoch.advance();
    login.setView({ status: 'starting', message: sessionStrings.loginStarting });
    ctx.shell.navigateMain(ctx.urls.waiting);
    if (!(await ctx.resetLoginState(epoch)) || login.generation() !== generation) return;
    let secret: string;
    try {
      secret = newSecret();
    } catch (error) {
      login.setView({ status: 'error', message: (error as Error).message });
      return;
    }
    // A timeout may still have created a request server-side; repeating is safe because
    // each POST yields a new request id and the orphan simply expires unclaimed.
    type Begun = { ok: true; grant: Grant; started: number } | { ok: false; error: LoginError };
    const begun = await retryTransient<Begun>(
      () => login.generation() === generation,
      async () => {
        const started = performance.now();
        try {
          return { ok: true, grant: await begin(http, ctx.serverBase, secret), started };
        } catch (error) {
          const failure = error instanceof LoginError ? error : new LoginError('failed', String(error));
          if (failure.kind === 'unreachable') {
            login.setMessage(failure.message);
            return undefined;
          }
          return { ok: false, error: failure };
        }
      },
      ctx.retry,
    );
    if (!begun || !begun.ok) {
      // A stale attempt's failure is moot.
      if (login.generation() !== generation) return;
      login.setView({
        status: 'error',
        message: begun && !begun.ok ? begun.error.message : sessionStrings.loginUnreachableFinal,
      });
      return;
    }
    const attempt: Attempt = {
      grant: begun.grant,
      secret,
      deadline: begun.started + begun.grant.expires_in * 1000,
      generation,
      epoch,
    };
    if (login.generation() !== generation || !session.epoch.matches(epoch)) {
      await action(http, ctx.serverBase, attempt, 'cancel').catch(() => undefined);
      return;
    }
    login.attempt = attempt;
    login.setView({ status: 'pending', message: sessionStrings.loginPendingConfirm, confirm_code: attempt.grant.confirm_code });
    if (!(await openBrowser(ctx, attempt.grant))) login.setMessage(sessionStrings.loginBrowserOpenFailed);
    dropStart();
    await pollUntilSettled(ctx, attempt);
  } finally {
    dropStart();
  }
}

/** Every consumer reads config.raw.cookie_name per request, so the new name applies at once. */
function adoptCookieName(ctx: FlowContext, name: string): void {
  if (ctx.config.raw.cookie_name === name) return;
  ctx.config.raw.cookie_name = name;
  try {
    ctx.saveCookieName(name);
  } catch (error) {
    // This session works; the next launch re-learns the name at its next login.
    console.error(`[auth] ${errorText(error)}`);
  }
}

async function pollUntilSettled(ctx: FlowContext, attempt: Attempt): Promise<void> {
  const { session, deviceLogin: login, http } = ctx;
  const { epoch, generation } = attempt;
  const sleep = ctx.sleep ?? ((ms: number) => delay(ms));
  const live = () => login.matches(attempt) && session.epoch.matches(epoch);
  let interval = clamp(attempt.grant.interval, 2, 10);
  for (;;) {
    await sleep(interval * 1000);
    if (!live()) break;
    let data: Record<string, unknown> | null = null;
    let failure: LoginError | null = null;
    try {
      data = await action(http, ctx.serverBase, attempt, 'poll');
    } catch (error) {
      failure = error instanceof LoginError ? error : new LoginError('failed', String(error));
    }
    if (!live()) break;
    if (failure) {
      if (failure.kind === 'expired') break;
      login.setMessage(failure.message);
      interval = Math.min(interval * 2, 10);
      continue;
    }
    interval = clamp(attempt.grant.interval, 2, 10);
    const status = typeof data?.status === 'string' ? data.status : '';
    if (status === 'pending') {
      login.setMessage(sessionStrings.loginWaitingBrowser);
      continue;
    }
    if (status === 'delivered') {
      const token = typeof data?.token === 'string' && data.token ? data.token : null;
      if (token === null) break;
      // The server names its session cookie; one that cannot go into a Cookie header is refused.
      const cookieName = typeof data?.cookie_name === 'string' ? data.cookie_name : '';
      if (!isCookieName(cookieName)) {
        login.setMessage(sessionStrings.loginCookieMismatch);
        break;
      }
      const release = await session.epoch.localWrite.lock();
      try {
        if (!live()) break;
        if (!session.accept(epoch, token)) break;
        adoptCookieName(ctx, cookieName);
        ctx.tokens.save(ctx.serverBase, token);
        session.epoch.activate(epoch);
      } finally {
        release();
      }
      ctx.hybrid?.onCloudLogin(epoch);
      if (login.generation() !== generation || !session.epoch.matches(epoch)) return;
      login.setView({ status: 'completed', message: sessionStrings.loginSucceeded, confirm_code: attempt.grant.confirm_code });
      login.attempt = null;
      ctx.shell.navigateMain(ctx.urls.home);
      ctx.shell.showMain();
      // A lost ack never delays the user entering the app.
      for (let i = 0; i < 3; i++) {
        if (!live()) break;
        try {
          await action(http, ctx.serverBase, attempt, 'ack');
          break;
        } catch {
          // retry
        }
      }
      return;
    }
    if (status === 'cancelled' || status === 'denied' || status === 'completed') {
      login.setMessage(sessionStrings.loginCancelledOrEnded);
    } else {
      login.setMessage(sessionStrings.loginInvalidResponse);
    }
    break;
  }
  if (login.generation() === generation) {
    login.setStatus('error');
    if (performance.now() >= attempt.deadline) login.setMessage(sessionStrings.loginErrorExpired);
    login.attempt = null;
  }
  await action(http, ctx.serverBase, attempt, 'cancel').catch(() => undefined);
}

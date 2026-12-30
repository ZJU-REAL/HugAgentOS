// Use the tool's own OAuth implementation so the backend never handles raw tokens.
const { realpathSync } = require('node:fs');
const { createRequire } = require('node:module');
const [cli, action, pollBudget] = process.argv.slice(require.main === module ? 2 : 1);
const fromCli = createRequire(realpathSync(cli));
const auth = fromCli('../lib/auth/token-auth');
const { loadTokenSession, isAccessTokenUsable } = fromCli('../lib/auth/token-store');

function status(session) {
  if (!session) return { status: 'disconnected' };
  return {
    status: 'connected',
    corp_id: session.corp_id,
    corp_name: session.corp_name,
    base_url: session.base_url,
    expires_at: session.expires_at,
  };
}

function refreshRejected(error, session) {
  const details = auth.getRefreshFailureDetails(error, session);
  return auth.isRefreshAuthRequired(error) || details.refreshErrorCode === 'invalid_grant';
}

async function probe() {
  let session = loadTokenSession();
  if (!session) return status(session);
  const reauthorize = { status: 'reauthorization_required' };
  if (isAccessTokenUsable(session) && await auth.verifyTokenSession(session)) return status(session);
  if (!session.refresh_token) return reauthorize;
  try {
    const refreshed = await auth.tokenRefresh();
    if (!refreshed.access_token) {
      return refreshRejected(refreshed, session) ? reauthorize : { status: 'unavailable' };
    }
    session = refreshed;
  } catch (error) {
    return refreshRejected(error, session) ? reauthorize : { status: 'unavailable' };
  }
  return await auth.verifyTokenSession(session) ? status(session) : reauthorize;
}

async function main() {
  switch (action) {
    case 'status':
      return status(loadTokenSession());
    case 'probe':
      return probe();
    case 'start': {
      const result = await auth.tokenLogin({ device: true, deviceRequestOnly: true, quiet: true });
      return {
        status: result.status,
        verification_url: result.verificationUriComplete,
        expires_at: result.expiresAt,
      };
    }
    case 'poll': {
      const result = await auth.tokenLogin({
        device: true,
        devicePoll: true,
        quiet: true,
        verifySession: true,
        timeoutMs: Number(pollBudget),
      });
      if (!result.access_token) return { status: result.status || 'unavailable' };
      return status(loadTokenSession());
    }
    case 'disconnect':
      await auth.tokenLogout({ allProfiles: true });
      // Discard any unredeemed device code as part of disconnect/cancel.
      fromCli('../lib/auth/oauth-device').clearPendingDeviceCode();
      return { status: 'disconnected' };
    default:
      throw new Error('Unknown Yida OAuth action');
  }
}

main().then(
  result => process.stdout.write(JSON.stringify(result) + '\n'),
  error => {
    const known = new Set(['device_timeout', 'device_code_expired', 'device_access_denied']);
    const verificationFailed = action === 'poll' && error.details?.reason === 'oauth_session_verification_failed';
    const status = verificationFailed ? 'verification_failed' :
      (known.has(error.code) ? error.code : 'unavailable');
    process.stdout.write(JSON.stringify({ status }) + '\n');
  },
);

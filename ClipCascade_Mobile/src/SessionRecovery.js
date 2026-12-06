// What the sync service does when the server no longer accepts its session
// cookie (a server restart drops every session): log in again with the saved
// credentials, or tell the user once that they are signed out. It must never
// retry in a tight loop, and never keep retrying a login the server refused.

import {isLoginCredential} from './LoginCredential';
import {authenticateSession, movedAccountsStore} from './LoginSession';

// Wait before the second, third and fourth attempt; then the steady interval.
// The first attempt is made at once.
export const RELOGIN_BACKOFF_MS = [5000, 15000, 60000];
export const RELOGIN_STEADY_MS = 5 * 60 * 1000;
// The server answers a temporary lockout (its brute-force protection locks an
// account or an address for one to a few minutes) exactly like a wrong
// password. A refused sign-in is tried once more after this long before the
// saved login is given up.
export const REFUSED_RETRY_MS = 2 * 60 * 1000;
const REQUEST_TIMEOUT_MS = 10000;

export const SIGNED_OUT_NOTICE =
  'Signed out: the server no longer accepts this session. Open ClipCascade and log in again.';
export const BAD_CREDENTIALS_NOTICE =
  'Signed out: the server refused the saved username or password. Open ClipCascade and log in again.';
// A password saved by a version before sign-in format 2 is the format 1
// digest, which cannot be turned into a format 2 credential
// (docs/LOGIN_FORMAT_2.md).
export const OUTDATED_SAVED_LOGIN_NOTICE =
  'Signed out: this version no longer uses passwords saved by older versions. Open ClipCascade and log in again.';
/** The notice for a sign-in the server will not take from a saved login. */
export const signInAgainNotice = message =>
  `Signed out: ${message} Open ClipCascade and log in again.`;
export const REFUSED_ONCE_MESSAGE =
  'the server refused the saved login (it may only be locked for a while)';

/** Delay before login attempt number `attempt` (0 = the first). */
export function reloginDelay(attempt) {
  if (attempt <= 0) {
    return 0;
  }
  return RELOGIN_BACKOFF_MS[attempt - 1] ?? RELOGIN_STEADY_MS;
}

// fetch with a timeout that also ends when the service is stopping.
const boundedFetch = (fetchRequest, signal) => async (url, options) => {
  const controller = new AbortController();
  const abort = () => controller.abort();
  signal?.addEventListener('abort', abort);
  if (signal?.aborted) {
    controller.abort();
  }
  const timer = setTimeout(abort, REQUEST_TIMEOUT_MS);
  try {
    return await fetchRequest(url, {...options, signal: controller.signal});
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', abort);
  }
};

/**
 * One attempt to log in again with the saved credentials.
 *
 * The password is only kept when the user chose to save it and encryption is
 * off; in every other case there is nothing to log in with.
 *
 * @returns {Promise<{outcome: 'recovered'|'retry'|'refused'|'signedOut', message?: string}>}
 */
export async function loginWithSavedCredentials({
  serverUrl,
  fetchRequest,
  signal,
  readSetting,
  saveSetting,
}) {
  const username = await readSetting('username');
  const password =
    (await readSetting('save_password')) === 'true' &&
    (await readSetting('cipher_enabled')) !== 'true'
      ? await readSetting('password')
      : '';
  if (!username || !password) {
    return {outcome: 'signedOut', message: SIGNED_OUT_NOTICE};
  }
  if (!isLoginCredential(password)) {
    return {outcome: 'signedOut', message: OUTDATED_SAVED_LOGIN_NOTICE};
  }
  const request = boundedFetch(fetchRequest, signal);
  let authentication;
  try {
    // No format 1 value: an account still stored in format 1 moves only
    // during a sign-in with the typed password.
    authentication = await authenticateSession({
      fetchRequest: request,
      serverUrl,
      username,
      credential: password,
      movedAccounts: movedAccountsStore(readSetting, saveSetting),
    });
  } catch (error) {
    return {outcome: 'retry', message: error?.message || String(error)};
  }
  if (authentication.badCredentials) {
    return {outcome: 'refused', message: BAD_CREDENTIALS_NOTICE};
  }
  if (
    authentication.incompatible ||
    authentication.upgradeRequired ||
    authentication.upgradeRefused
  ) {
    return {outcome: 'signedOut', message: signInAgainNotice(authentication.message)};
  }
  if (!authentication.ok) {
    return {outcome: 'retry', message: authentication.message};
  }
  // Logging out later needs the token of the new session.
  try {
    const response = await request(serverUrl + '/csrf-token', {
      method: 'GET',
      credentials: 'include',
    });
    if (response.ok) {
      const {token} = await response.json();
      if (typeof token === 'string') {
        await saveSetting('csrf_token', token);
      }
    }
  } catch {
    // The session itself is valid; the app fetches a token again at login.
  }
  return {outcome: 'recovered'};
}

/**
 * Paces login attempts for one service run.
 *
 * `attempt()` waits as long as the backoff asks, then tries once. `reset()`
 * is called when the server answers an authenticated request again, so the
 * next expiry starts from an immediate attempt. A refused login is tried
 * once more, REFUSED_RETRY_MS later, before it signs the device out.
 */
export function createSessionRecovery({login, wait}) {
  let attempts = 0;
  let refused = false;
  return {
    reset() {
      attempts = 0;
      refused = false;
    },
    // True while earlier attempts of this expiry have not succeeded.
    failed() {
      return attempts > 0;
    },
    async attempt() {
      const delay = Math.max(
        reloginDelay(attempts),
        refused ? REFUSED_RETRY_MS : 0,
      );
      attempts += 1;
      if (delay > 0) {
        await wait(delay);
      }
      const result = await login();
      if (result.outcome !== 'refused') {
        return result;
      }
      if (refused) {
        return {outcome: 'signedOut', message: result.message};
      }
      refused = true;
      return {outcome: 'retry', message: REFUSED_ONCE_MESSAGE};
    },
  };
}

import {DOMParser} from 'react-native-html-parser';
import {LOGIN_FORMAT} from './LoginCredential';

// Sign-in format 2 (docs/LOGIN_FORMAT_2.md). The texts match the desktop app.
export const SERVER_FORMAT_TOO_OLD =
  'This server does not support the sign-in format of this ClipCascade version. ' +
  'Update the ClipCascade server first. Your password was not sent.';
export const UPGRADE_NEEDS_PASSWORD =
  'The server still keeps this account in the old sign-in format. ' +
  'Sign in once with your password to move it to the new format.';
export const UPGRADE_REFUSED =
  'The server asked for the old sign-in format, but this device has already signed in ' +
  'to this account with the new format, so nothing was sent. If the server was restored ' +
  'from an older backup, sign in once on its web page, or ask its administrator to set a new password.';
export const newerFormatMessage = format =>
  `This server uses a newer sign-in format (${format}). ` +
  'Update ClipCascade on this device. Your password was not sent.';

// Server and username pairs this device has signed in to with format 2. A
// server that later asks such a pair for the format 1 value is refused: that
// request would only make sense against a server restored from a backup, or
// one that wants the weaker value.
export const MOVED_ACCOUNTS_KEY = 'login_format_2_accounts';
export const MOVED_ACCOUNTS_LIMIT = 32;

// Scheme and host compare case-insensitively; the path and a trailing slash
// do not make a different server.
function accountKey(serverUrl, username) {
  const url = String(serverUrl || '').trim().replace(/\/+$/, '');
  const match = /^([a-z][a-z0-9+.-]*:\/\/[^/]+)(.*)$/i.exec(url);
  const normalized = match ? match[1].toLowerCase() + match[2] : url;
  return `${normalized}\n${username}`;
}

/** The remembered format 2 accounts, kept with the app's other settings. */
export function movedAccountsStore(readSetting, saveSetting) {
  const load = async () => {
    try {
      let value = await readSetting(MOVED_ACCOUNTS_KEY);
      if (typeof value === 'string') {
        value = JSON.parse(value);
      }
      return Array.isArray(value) ? value.filter(item => typeof item === 'string') : [];
    } catch {
      return [];
    }
  };
  return {
    async has(serverUrl, username) {
      return (await load()).includes(accountKey(serverUrl, username));
    },
    async add(serverUrl, username) {
      const key = accountKey(serverUrl, username);
      const accounts = (await load()).filter(item => item !== key);
      accounts.push(key);
      await saveSetting(
        MOVED_ACCOUNTS_KEY,
        JSON.stringify(accounts.slice(-MOVED_ACCOUNTS_LIMIT)),
      );
    },
  };
}

/** The fields of the server's login form: its CSRF token and sign-in format. */
export function parseLoginPage(html) {
  const doc = new DOMParser({
    // A page that is not the login form is reported by the caller.
    errorHandler: {warning() {}, error() {}, fatalError() {}},
  }).parseFromString(html, 'text/html');
  const fields = {csrfToken: '', loginFormat: ''};
  const inputs = doc.getElementsByTagName('input');
  for (let i = 0; i < inputs.length; i++) {
    const name = inputs[i].getAttribute('name');
    if (name === '_csrf') {
      fields.csrfToken = inputs[i].getAttribute('value') || '';
    } else if (name === 'login_format') {
      fields.loginFormat = inputs[i].getAttribute('value') || '';
    }
  }
  return fields;
}

/** The hidden _csrf field of the server's login form, or '' when absent. */
export function parseLoginCsrfToken(html) {
  return parseLoginPage(html).csrfToken;
}

function asksForUpgrade(response, body) {
  if (response.status !== 409) {
    return false;
  }
  try {
    return JSON.parse(body).error === 'login_upgrade_required';
  } catch {
    return false;
  }
}

/**
 * Signs in with format 2: the credential, never the password.
 *
 * legacyCredential is a function returning the format 1 value of the typed
 * password. Only a sign-in with the typed password passes it; it is called
 * and sent only when the server answers that the account is still stored in
 * format 1, and never for an account this device has already signed in to
 * with format 2 (movedAccounts).
 *
 * React Native's cookie jar handles both anonymous and rotated login cookies.
 * A reused session does not have to produce another Set-Cookie response header.
 */
export async function authenticateSession({
  fetchRequest,
  serverUrl,
  username,
  credential,
  legacyCredential = null,
  movedAccounts = null,
}) {
  const page = await fetchRequest(serverUrl + '/login', {
    method: 'GET',
    credentials: 'include',
  });
  if (!page.ok) {
    return { ok: false, message: `Failed to fetch login page: ${page.status}` };
  }

  const {csrfToken, loginFormat} = parseLoginPage(await page.text());
  if (!csrfToken) {
    return {
      ok: false,
      message:
        'No CSRF token found. Check the server URL and proxy login page.',
    };
  }
  if (loginFormat !== LOGIN_FORMAT) {
    const newer = /^\d+$/.test(loginFormat) && Number(loginFormat) > Number(LOGIN_FORMAT);
    return {
      ok: false,
      incompatible: true,
      message: newer ? newerFormatMessage(loginFormat) : SERVER_FORMAT_TOO_OLD,
    };
  }

  const form = new URLSearchParams();
  form.append('username', username);
  form.append('password', credential);
  form.append('login_format', LOGIN_FORMAT);
  form.append('_csrf', csrfToken);
  const post = () =>
    fetchRequest(serverUrl + '/login', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: form.toString(),
    });

  let response = await post();
  let body = await response.text();
  let moved = false;
  if (asksForUpgrade(response, body)) {
    if (!legacyCredential) {
      return {ok: false, upgradeRequired: true, message: UPGRADE_NEEDS_PASSWORD};
    }
    if (movedAccounts && (await movedAccounts.has(serverUrl, username))) {
      return {ok: false, upgradeRefused: true, message: UPGRADE_REFUSED};
    }
    form.append('legacy_password', legacyCredential());
    response = await post();
    body = await response.text();
    moved = true;
  }

  if (response.status === 426) {
    return {
      ok: false,
      incompatible: true,
      message:
        body.trim() ||
        'The server needs a newer sign-in format. Update ClipCascade on this device.',
    };
  }
  if (body.toLowerCase().includes('bad credentials')) {
    return {
      ok: false,
      badCredentials: true,
      message: 'Incorrect username or password.',
    };
  }
  if (!response.ok) {
    let message = `Login failed: ${response.status}`;
    if (response.status === 403) {
      message =
        'Login rejected (403). Check session cookies and reverse-proxy HTTPS settings.';
    } else if (response.status === 400 && body.trim()) {
      message = `Login failed: ${body.trim()}`;
    }
    return { ok: false, message };
  }

  // fetch follows redirects, so even a failed login can finish with HTTP 200.
  const session = await fetchRequest(serverUrl + '/validate-session', {
    method: 'GET',
    credentials: 'include',
  });
  if (!session.ok || (await session.text()) !== 'OK') {
    return {
      ok: false,
      message:
        'Login could not be verified. Check credentials, session cookies, and reverse-proxy settings.',
    };
  }
  if (movedAccounts) {
    try {
      await movedAccounts.add(serverUrl, username);
    } catch {
      // The sign-in itself succeeded; the next one remembers the account.
    }
  }
  return { ok: true, status: response.status, moved };
}

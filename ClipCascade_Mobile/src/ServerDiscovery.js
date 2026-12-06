import {validateServerUrl, validateWebSocketUrl} from './networkPolicy';

const ENDPOINTS = {P2P: '/p2psignaling', P2S: '/clipsocket'};

// Scheme, host, port and path of an http(s) URL, parsed by hand rather than
// with React Native's URL polyfill. A missing port is the scheme's default:
// OkHttp leaves a default port out of the URL it reports, so a server saved
// as "https://host:443" is redirected to "https://host/login".
const URL_PARTS =
  /^(https?):\/\/([^/?#:@\\]+)(?::([0-9]+))?(\/[^?#]*)?(?:[?#][^]*)?$/i;

function urlParts(url) {
  const match = URL_PARTS.exec(String(url || ''));
  if (!match) {
    return null;
  }
  const scheme = match[1].toLowerCase();
  const port = Number(match[3] || (scheme === 'https' ? 443 : 80));
  return {
    origin: `${scheme}://${match[2].toLowerCase()}:${port}`,
    path: match[4] || '/',
  };
}

// The login page of this server, not a page of the same name elsewhere.
function isLoginPage(url, base) {
  const page = urlParts(url);
  const server = urlParts(base);
  return Boolean(
    page && server && page.origin === server.origin && page.path === '/login',
  );
}

// Authentication and transport configuration have separate lifetimes.
export async function discoverServer(saved, fetchRequest = fetch, signal) {
  // Every discovery runs the cleartext policy again: the service calls this on
  // each reconnect with a URL read back from storage, not one the user just typed.
  const base = validateServerUrl(saved.server_url);
  // The WebSocket URL is always rebuilt from the validated origin, never taken
  // from storage or from a server response.
  const websocketUrl = mode =>
    validateWebSocketUrl(base.replace(/^http/, 'ws') + ENDPOINTS[mode]);
  const request = async path => {
    const controller = new AbortController();
    const abort = () => controller.abort();
    signal?.addEventListener('abort', abort);
    if (signal?.aborted) controller.abort();
    const timer = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetchRequest(base + path, {
        method: 'GET', credentials: 'include', signal: controller.signal,
        headers: {'Cache-Control': 'no-cache'},
      });
      // A dead session answers with 401/403, or with a redirect to the login
      // page that fetch follows and reports as an ordinary 200.
      if (
        response.status === 401 ||
        response.status === 403 ||
        isLoginPage(response.url, base)
      ) {
        const error = new Error('The server no longer accepts this session');
        error.status = response.status;
        error.sessionExpired = true;
        throw error;
      }
      if (!response.ok) {
        const error = new Error(`Server discovery failed (${response.status})`);
        error.status = response.status;
        throw error;
      }
      return await response.json();
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener('abort', abort);
    }
  };
  let mode;
  try {
    ({mode} = await request('/server-mode'));
  } catch (error) {
    if (error.status === 404 && ['P2P', 'P2S'].includes(saved.server_mode) && saved.websocket_url) {
      return {...saved, server_url: base, websocket_url: websocketUrl(saved.server_mode)};
    }
    throw error;
  }
  if (!['P2P', 'P2S'].includes(mode)) {
    throw new Error(`Unsupported server mode: ${mode}`);
  }
  let stun = '';
  let maxsize = -1;
  if (mode === 'P2P') {
    ({url: stun} = await request('/stun-url'));
    if (typeof stun !== 'string') throw new Error('Invalid server STUN URL');
  } else {
    ({maxsize} = await request('/max-size'));
    if (!Number.isSafeInteger(maxsize) || maxsize < 0) {
      throw new Error('Invalid server clipboard size limit');
    }
  }
  return {
    ...saved,
    server_url: base,
    server_mode: mode,
    websocket_url: websocketUrl(mode),
    stun_url: stun,
    maxsize: String(maxsize),
  };
}

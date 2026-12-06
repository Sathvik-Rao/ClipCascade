/**
 * A session the server has dropped is repaired with the saved credentials,
 * paced by a backoff, or reported once when that is not possible.
 *
 * @format
 */

import React from 'react';
import ReactTestRenderer from 'react-test-renderer';
import AsyncStorage from '@react-native-async-storage/async-storage';
import {NativeModules} from 'react-native';
import notifee from '@notifee/react-native';
import {getDataFromAsyncStorage, setDataInAsyncStorage} from '../AsyncStorageManagement';
import {discoverServer} from '../ServerDiscovery';
import {authenticateSession, parseLoginCsrfToken} from '../LoginSession';
import {
  BAD_CREDENTIALS_NOTICE,
  REFUSED_ONCE_MESSAGE,
  REFUSED_RETRY_MS,
  SIGNED_OUT_NOTICE,
  createSessionRecovery,
  loginWithSavedCredentials,
  reloginDelay,
} from '../SessionRecovery';

jest.mock('@stomp/stompjs', () => {
  const clients = [];
  class Client {
    constructor(config) {
      Object.assign(this, config);
      this.connected = false;
      this.subscriptions = [];
      clients.push(this);
    }
    activate() {
      setTimeout(async () => {
        await this.beforeConnect?.();
        this.socket = this.webSocketFactory();
        const {DeviceEventEmitter: events} = require('react-native');
        events.emit('CLIPCASCADE_STOMP_SOCKET', {id: this.socket._id, type: 'open'});
        this.connected = true;
        await this.onConnect({});
      }, 0);
    }
    subscribe(destination, callback) {
      this.subscriptions.push({destination, callback});
      return {unsubscribe() {}};
    }
    publish() {}
    async deactivate() {
      this.connected = false;
    }
  }
  return {Client, __clients: clients};
});

const SERVER = 'https://clip.example.com';
// A saved login is the format 2 credential (docs/LOGIN_FORMAT_2.md).
const SECRET = 'c'.repeat(64);
const LOGIN_PAGE =
  '<html><body><form method="post" action="/login">' +
  '<input type="hidden" name="login_format" value="2"/>' +
  '<input type="text" name="username"/><input type="password" name="password"/>' +
  '<input type="hidden" name="_csrf" value="token-1"/></form></body></html>';

const json = body => ({ok: true, status: 200, url: '', json: async () => body, text: async () => JSON.stringify(body)});
const text = (body, extra = {}) => ({
  ok: true,
  status: 200,
  url: '',
  text: async () => body,
  json: async () => JSON.parse(body),
  ...extra,
});

/**
 * A server whose session can be alive or dead. While it is dead every
 * authenticated endpoint ends on the login page, as a followed redirect does.
 */
const fakeServer = ({password = SECRET, mode = 'P2S'} = {}) => {
  const server = {alive: false, logins: 0, requests: [], loginDown: false};
  server.fetch = jest.fn(async (url, options = {}) => {
    const path = url.slice(SERVER.length);
    server.requests.push(`${options.method || 'GET'} ${path}`);
    if (path === '/login' && options.method === 'POST') {
      server.logins += 1;
      const sent = new URLSearchParams(options.body);
      if (sent.get('login_format') !== '2') {
        return {ok: false, status: 426, url, text: async () => 'Update ClipCascade', json: async () => ({})};
      }
      if (sent.get('password') !== password || sent.get('_csrf') !== 'token-1') {
        return text('<html>Bad credentials</html>', {url: SERVER + '/login?error'});
      }
      server.alive = true;
      return text('<html>home</html>', {url: SERVER + '/'});
    }
    if (path === '/login') {
      if (server.loginDown) {
        return {ok: false, status: 502, url, text: async () => '', json: async () => ({})};
      }
      return text(LOGIN_PAGE, {url});
    }
    if (!server.alive) {
      return text(LOGIN_PAGE, {url: SERVER + '/login'});
    }
    switch (path) {
      case '/validate-session':
        return text('OK', {url});
      case '/csrf-token':
        return json({token: 'fresh-csrf'});
      case '/server-mode':
        return json({mode});
      case '/max-size':
        return json({maxsize: 1048576});
      default:
        return {ok: false, status: 404, url, text: async () => '', json: async () => ({})};
    }
  });
  return server;
};

describe('detecting a dead session during discovery', () => {
  const saved = {server_url: SERVER};

  test('a redirect to the login page is a dead session', async () => {
    const server = fakeServer();
    await expect(discoverServer(saved, server.fetch)).rejects.toMatchObject({
      sessionExpired: true,
    });
  });

  test.each([401, 403])('HTTP %i is a dead session', async status => {
    const fetchRequest = async url => ({ok: false, status, url, json: async () => ({})});
    await expect(discoverServer(saved, fetchRequest)).rejects.toMatchObject({
      sessionExpired: true,
      status,
    });
  });

  test('the login page with a query string is still the login page', async () => {
    const fetchRequest = async () => text(LOGIN_PAGE, {url: SERVER + '/login?expired'});
    await expect(discoverServer(saved, fetchRequest)).rejects.toMatchObject({
      sessionExpired: true,
    });
  });

  test.each([
    ['https://clip.example.com:443', 'https://clip.example.com/login'],
    ['https://clip.example.com', 'https://clip.example.com:443/login'],
    ['http://10.0.0.5:80', 'http://10.0.0.5/login?expired'],
    ['https://clip.example.com', 'HTTPS://CLIP.EXAMPLE.COM/login'],
  ])('saved as %s, redirected to %s: a dead session', async (url, finalUrl) => {
    const fetchRequest = async () => text(LOGIN_PAGE, {url: finalUrl});
    await expect(
      discoverServer({server_url: url}, fetchRequest),
    ).rejects.toMatchObject({sessionExpired: true});
  });

  test.each([
    ['a server error', {ok: false, status: 500, url: SERVER + '/server-mode'}],
    ['the login page on another port', {ok: true, status: 200, url: SERVER + ':8443/login'}],
    ['the login page over the other scheme', {ok: true, status: 200, url: 'http://clip.example.com/login'}],
    ['a login page under another path', {ok: true, status: 200, url: SERVER + '/app/login'}],
    ['an HTML page from somewhere else', {ok: true, status: 200, url: 'https://portal.example.net/login'}],
    ['a page that only starts like the login path', {ok: true, status: 200, url: SERVER + '/login-help'}],
  ])('%s is not a dead session', async (_name, response) => {
    const fetchRequest = async () => ({
      ...response,
      json: async () => {
        throw new SyntaxError('Unexpected token <');
      },
    });
    const error = await discoverServer(saved, fetchRequest).catch(caught => caught);
    expect(error).toBeInstanceOf(Error);
    expect(error.sessionExpired).toBeUndefined();
  });

  test('a live session is discovered as before', async () => {
    const server = fakeServer();
    server.alive = true;
    await expect(discoverServer(saved, server.fetch)).resolves.toMatchObject({
      server_mode: 'P2S',
      websocket_url: 'wss://clip.example.com/clipsocket',
    });
  });
});

describe('login form', () => {
  test('the CSRF field is read from the login page', () => {
    expect(parseLoginCsrfToken(LOGIN_PAGE)).toBe('token-1');
    expect(parseLoginCsrfToken('<html><body>no form</body></html>')).toBe('');
  });

  test('refused credentials are told apart from other failures', async () => {
    const server = fakeServer();
    const refused = await authenticateSession({
      fetchRequest: server.fetch,
      serverUrl: SERVER,
      username: 'user',
      credential: 'f'.repeat(64),
    });
    expect(refused).toMatchObject({ok: false, badCredentials: true});
    server.loginDown = true;
    const down = await authenticateSession({
      fetchRequest: server.fetch,
      serverUrl: SERVER,
      username: 'user',
      credential: SECRET,
    });
    expect(down.ok).toBe(false);
    expect(down.badCredentials).toBeUndefined();
  });
});

describe('logging in again with saved credentials', () => {
  const settingsReader = settings => async key => settings[key] ?? null;
  const SAVED = {username: 'user', password: SECRET, save_password: 'true', cipher_enabled: 'false'};

  const attempt = (server, settings, saveSetting = jest.fn()) =>
    loginWithSavedCredentials({
      serverUrl: SERVER,
      fetchRequest: server.fetch,
      readSetting: settingsReader(settings),
      saveSetting,
    });

  test('a saved password restores the session and refreshes the CSRF token', async () => {
    const server = fakeServer();
    const saveSetting = jest.fn();
    await expect(attempt(server, SAVED, saveSetting)).resolves.toEqual({outcome: 'recovered'});
    expect(server.alive).toBe(true);
    expect(saveSetting).toHaveBeenCalledWith('csrf_token', 'fresh-csrf');
  });

  test.each([
    ['no password was saved', {...SAVED, password: ''}],
    ['saving the password is off', {...SAVED, save_password: 'false'}],
    ['encryption is on, so no password is kept', {...SAVED, cipher_enabled: 'true'}],
    ['no username is stored', {...SAVED, username: ''}],
  ])('signed out without contacting the server when %s', async (_name, settings) => {
    const server = fakeServer();
    await expect(attempt(server, settings)).resolves.toEqual({
      outcome: 'signedOut',
      message: SIGNED_OUT_NOTICE,
    });
    expect(server.fetch).not.toHaveBeenCalled();
  });

  test('a refused password is reported as refused, not retried at once', async () => {
    const server = fakeServer({password: 'changed'});
    await expect(attempt(server, SAVED)).resolves.toEqual({
      outcome: 'refused',
      message: BAD_CREDENTIALS_NOTICE,
    });
    expect(server.logins).toBe(1);
  });

  test('an unreachable login page is retried later', async () => {
    const server = fakeServer();
    server.loginDown = true;
    await expect(attempt(server, SAVED)).resolves.toMatchObject({outcome: 'retry'});
    const offline = {fetch: jest.fn(async () => { throw new Error('Network request failed'); })};
    await expect(attempt(offline, SAVED)).resolves.toEqual({
      outcome: 'retry',
      message: 'Network request failed',
    });
  });
});

describe('backoff', () => {
  test('first attempt at once, then 5 s, 15 s, 60 s, then every 5 minutes', () => {
    expect([0, 1, 2, 3, 4, 5, 50].map(reloginDelay)).toEqual([
      0, 5000, 15000, 60000, 300000, 300000, 300000,
    ]);
  });

  test('attempts wait for the backoff and start over after a reset', async () => {
    const waits = [];
    const login = jest.fn(async () => ({outcome: 'retry', message: 'down'}));
    const recovery = createSessionRecovery({login, wait: async delay => waits.push(delay)});
    expect(recovery.failed()).toBe(false);
    for (let i = 0; i < 6; i++) {
      await recovery.attempt();
    }
    expect(waits).toEqual([5000, 15000, 60000, 300000, 300000]);
    expect(login).toHaveBeenCalledTimes(6);
    expect(recovery.failed()).toBe(true);
    recovery.reset();
    expect(recovery.failed()).toBe(false);
    await recovery.attempt();
    expect(waits).toHaveLength(5);
  });
});

describe('a refused login', () => {
  const refused = {outcome: 'refused', message: BAD_CREDENTIALS_NOTICE};

  test('is tried once more two minutes later, then signs out', async () => {
    const waits = [];
    const login = jest.fn(async () => refused);
    const recovery = createSessionRecovery({login, wait: async delay => waits.push(delay)});
    // A lockout looks the same as a wrong password: not given up yet.
    await expect(recovery.attempt()).resolves.toEqual({
      outcome: 'retry',
      message: REFUSED_ONCE_MESSAGE,
    });
    await expect(recovery.attempt()).resolves.toEqual({
      outcome: 'signedOut',
      message: BAD_CREDENTIALS_NOTICE,
    });
    expect(waits).toEqual([REFUSED_RETRY_MS]);
    expect(REFUSED_RETRY_MS).toBe(120000);
  });

  test('that then succeeds is forgotten', async () => {
    const outcomes = [refused, {outcome: 'recovered'}, refused];
    const login = jest.fn(async () => outcomes.shift());
    const recovery = createSessionRecovery({login, wait: async () => {}});
    await recovery.attempt();
    await expect(recovery.attempt()).resolves.toEqual({outcome: 'recovered'});
    recovery.reset();
    // A later refusal gets its one more try again.
    await expect(recovery.attempt()).resolves.toMatchObject({outcome: 'retry'});
  });
});

describe('app', () => {
  test('shows the login form once when the service reports being signed out', async () => {
    const bridge = NativeModules.NativeBridgeModule;
    const original = bridge.getFlagsSync.getMockImplementation();
    const idle = {wsIsRunning: 'false', wsStatusMessage: '', server_mode: 'P2S'};
    let notice = '';
    let reads = 0;
    bridge.getFlagsSync.mockImplementation(() => {
      const flags = {...idle, session_expired: notice};
      if (notice) reads += 1;
      notice = '';
      return JSON.stringify(flags);
    });
    await AsyncStorage.clear();
    await AsyncStorage.setItem('server_url', JSON.stringify(SERVER));
    // A valid session, so the app starts on its sync page.
    global.fetch = jest.fn(async url => text('OK', {url}));
    const App = require('../App').default;
    let renderer;
    await ReactTestRenderer.act(async () => {
      renderer = ReactTestRenderer.create(<App />);
    });
    try {
      await ReactTestRenderer.act(async () => {
        await new Promise(resolve => setTimeout(resolve, 600));
      });
      expect(JSON.stringify(renderer.toJSON())).not.toContain('Signed out');
      await AsyncStorage.setItem('session_expired', JSON.stringify(SIGNED_OUT_NOTICE));
      notice = SIGNED_OUT_NOTICE;
      await ReactTestRenderer.act(async () => {
        await new Promise(resolve => setTimeout(resolve, 700));
      });
      const screen = JSON.stringify(renderer.toJSON());
      expect(screen).toContain(SIGNED_OUT_NOTICE);
      expect(screen).toContain('Password');
      expect(reads).toBe(1);
      // The notice is cleared so the next start does not repeat it.
      expect(JSON.parse(await AsyncStorage.getItem('session_expired'))).toBe('');
    } finally {
      await ReactTestRenderer.act(async () => {
        renderer.unmount();
        await new Promise(resolve => setTimeout(resolve, 350));
      });
      bridge.getFlagsSync.mockImplementation(original);
    }
  });
});

describe('sync service with a dead session', () => {
  const bridge = NativeModules.NativeBridgeModule;
  let flags;
  let currentRun;
  let stopRequested;
  let stopCalls;

  const waitFor = async (condition, timeout = 5000) => {
    const deadline = Date.now() + timeout;
    while (!condition()) {
      if (Date.now() > deadline) throw new Error('Timed out waiting for condition');
      await new Promise(resolve => setTimeout(resolve, 10));
    }
  };

  const installBridge = () => {
    flags = {wsIsRunning: 'true'};
    currentRun = '';
    stopRequested = false;
    stopCalls = [];
    bridge.getServiceRunIdSync.mockImplementation(() => currentRun);
    bridge.requestServiceRunStopSync.mockImplementation((id, disableSync) => {
      stopCalls.push(disableSync);
      if (id && id === currentRun) stopRequested = true;
    });
    bridge.claimServiceRunSync.mockImplementation(() => {
      currentRun = `run-${Date.now()}`;
      stopRequested = false;
      return currentRun;
    });
    bridge.activateServiceRunSync.mockImplementation(id => id === currentRun);
    bridge.isServiceRunCurrentSync.mockImplementation(id => id === currentRun && !stopRequested);
    bridge.releaseServiceRunSync.mockImplementation(id => {
      if (id === currentRun) currentRun = '';
    });
    bridge.setServiceRunValueSync.mockImplementation((id, key, value) => {
      flags[key] = value;
      AsyncStorage.setItem(key, JSON.stringify(value));
      return true;
    });
    bridge.getFlagsSync.mockImplementation(() => JSON.stringify(flags));
  };

  const startService = async settings => {
    await AsyncStorage.clear();
    installBridge();
    const all = {
      server_url: SERVER,
      server_mode: 'P2S',
      websocket_url: 'wss://clip.example.com/clipsocket',
      cipher_enabled: 'false',
      maxsize: '1048576',
      username: 'user',
      wsIsRunning: 'true',
      ...settings,
    };
    for (const [key, value] of Object.entries(all)) {
      await setDataInAsyncStorage(key, value);
    }
    notifee.registerForegroundService.mockClear();
    notifee.displayNotification.mockClear();
    const start = require('../StartForegroundService');
    const [started] = await start();
    expect(started).toBe(true);
    return notifee.registerForegroundService.mock.calls[0][0]({});
  };

  const signedOutNotifications = () =>
    notifee.displayNotification.mock.calls.filter(
      ([notification]) => notification.id === 'ClipCascade_Signed_Out_Notification_Id',
    );

  test('logs in again by itself and connects', async () => {
    const server = fakeServer();
    global.fetch = server.fetch;
    // The keychain still holds the dead session's token, as after a UI login.
    const service = startService({
      save_password: 'true',
      password: SECRET,
      csrf_token: 'dead-session-token',
    });
    const {__clients} = require('@stomp/stompjs');
    const before = __clients.length;
    await waitFor(() => __clients[before]?.subscriptions.length === 1);
    expect(server.logins).toBe(1);
    expect(flags.session_expired).toBeUndefined();
    expect(signedOutNotifications()).toHaveLength(0);
    // Logout reads the token from here; it must be the new session's.
    expect(await getDataFromAsyncStorage('csrf_token')).toBe('fresh-csrf');
    // Only in the keychain: never in the plaintext run store or AsyncStorage.
    expect(flags.csrf_token).toBeUndefined();
    expect(await AsyncStorage.getItem('csrf_token')).toBeNull();
    flags.wsIsRunning = 'false';
    await AsyncStorage.setItem('wsIsRunning', JSON.stringify('false'));
    await service;
  });

  test('a refused saved password is tried once more, then stops sync and says so once', async () => {
    const server = fakeServer({password: 'changed'});
    global.fetch = server.fetch;
    // The two-minute wait before the second try is cut short here.
    const realSetTimeout = global.setTimeout;
    const longWaits = [];
    global.setTimeout = (callback, delay, ...rest) => {
      if (delay >= 60000) {
        longWaits.push(delay);
        delay = 1;
      }
      return realSetTimeout(callback, delay, ...rest);
    };
    try {
      await startService({save_password: 'true', password: SECRET});
    } finally {
      global.setTimeout = realSetTimeout;
    }
    expect(longWaits).toEqual([REFUSED_RETRY_MS]);
    expect(server.logins).toBe(2);
    expect(flags.session_expired).toBe(BAD_CREDENTIALS_NOTICE);
    expect(flags.wsStatusMessage).toBe('❌ ' + BAD_CREDENTIALS_NOTICE);
    expect(signedOutNotifications()).toHaveLength(1);
    // Sync is switched off, so the service is not restarted into the same state.
    expect(stopCalls).toContain(true);
    expect(flags.wsIsRunning).toBe('false');
  });

  test('without saved credentials it signs out once instead of retrying', async () => {
    const server = fakeServer();
    global.fetch = server.fetch;
    await startService({save_password: 'false'});
    expect(server.logins).toBe(0);
    expect(server.requests).toEqual(['GET /server-mode']);
    expect(flags.session_expired).toBe(SIGNED_OUT_NOTICE);
    expect(signedOutNotifications()).toHaveLength(1);
    expect(stopCalls).toContain(true);
    expect(flags.wsIsRunning).toBe('false');
  });
});

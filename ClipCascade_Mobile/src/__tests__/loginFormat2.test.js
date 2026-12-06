/**
 * Sign-in format 2 (docs/LOGIN_FORMAT_2.md): the credential the app sends in
 * place of the password, and how an account still stored in format 1 is moved.
 *
 * @format
 */

import {Buffer} from 'buffer';
import nodeCrypto from 'crypto';
import {
  deriveLoginCredential,
  isLoginCredential,
  legacyLoginCredential,
} from '../LoginCredential';
import {
  MOVED_ACCOUNTS_KEY,
  MOVED_ACCOUNTS_LIMIT,
  SERVER_FORMAT_TOO_OLD,
  UPGRADE_NEEDS_PASSWORD,
  UPGRADE_REFUSED,
  authenticateSession,
  movedAccountsStore,
  newerFormatMessage,
  parseLoginPage,
} from '../LoginSession';
import {
  OUTDATED_SAVED_LOGIN_NOTICE,
  loginWithSavedCredentials,
  signInAgainNotice,
} from '../SessionRecovery';

const VECTORS = [
  ['admin', 'test-admin-password', 'ee03421f32d9912e373e907640bdc134eb00729de186c604d8b53686c209bb49'],
  ['alice', 'correct horse battery staple', 'c89198794905b60722d64a9b3182cc473dcde69be2fa7a4583ec76f0158803ef'],
  [
    'Ünïcødé',
    'пароль \u{1f511} Ünïcødé',
    '7c564f36879181cc603cf288a1e8b929c91180d6e90ce2b71b7c383c180adc4f',
  ],
  ['admin', 'admin123', 'e4c7571b273fb9b4b27fa6c73f41e0055d9b042dfe412796ca8ee8a06b418b06'],
];

// LoginCredential as it runs on Android: the PBKDF2 module hands both inputs
// to its native code in base64. The stand-in does what Pbkdf2Module.java does:
// decode, PKCS5S2 with the digest, answer in base64 with a line break.
function loadForAndroid() {
  const derive = jest.fn(async (password64, salt64, iterations, keySize, hash) =>
    nodeCrypto
      .pbkdf2Sync(
        Buffer.from(password64, 'base64'),
        Buffer.from(salt64, 'base64'),
        iterations,
        keySize,
        hash,
      )
      .toString('base64') + '\n',
  );
  let loaded;
  jest.isolateModules(() => {
    jest.doMock('react-native', () => ({
      NativeModules: {Pbkdf2: {derive, deriveSync: derive}},
      Platform: {OS: 'android'},
    }));
    jest.doMock('@react-native-module/utility', () => ({
      Environment: 'NativeMobile',
      PlatformType: 'Hermes',
    }));
    loaded = require('../LoginCredential');
  });
  return {login: loaded, derive};
}

describe('the credential', () => {
  test('matches the published vectors on Android, through the native module', async () => {
    const {login, derive} = loadForAndroid();
    for (const [username, password, expected] of VECTORS) {
      await expect(login.deriveLoginCredential(username, password)).resolves.toBe(expected);
    }
    expect(derive).toHaveBeenCalledTimes(VECTORS.length * 2);
  });

  test('matches a published vector on the JavaScript fallback (iOS)', async () => {
    const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
    try {
      const [username, password, expected] = VECTORS[2];
      await expect(deriveLoginCredential(username, password)).resolves.toBe(expected);
    } finally {
      warn.mockRestore();
    }
  });

  test('the format 1 value is SHA3-512 of the password', () => {
    expect(legacyLoginCredential('admin123')).toBe(
      '5ec73815fe122068a506d57c351bdae988495237ba77b483e2ae01c3df3e7899' +
        '9e9870990b7d99a86906b6cbe2080b1ca5487646bdc70bba185e069f87260dea',
    );
  });

  test('only a format 2 credential counts as a saved login', () => {
    expect(isLoginCredential(VECTORS[0][2])).toBe(true);
    expect(isLoginCredential(VECTORS[0][2].toUpperCase())).toBe(false);
    expect(isLoginCredential(legacyLoginCredential('admin123'))).toBe(false);
    expect(isLoginCredential('')).toBe(false);
    expect(isLoginCredential(null)).toBe(false);
  });
});

const SERVER = 'https://clip.example.com';
const CREDENTIAL = 'a'.repeat(64);
const DIGEST = 'b'.repeat(128);
const page = format =>
  '<html><body><form method="post" action="/login">' +
  (format ? `<input type="hidden" name="login_format" value="${format}"/>` : '') +
  '<input type="hidden" name="_csrf" value="token-1"/></form></body></html>';

const respond = (status, body, url) => ({
  ok: status >= 200 && status < 300,
  status,
  url,
  text: async () => body,
  json: async () => JSON.parse(body),
});

/**
 * A server with one account. A format 1 account answers 409 until a request
 * carries the right legacy_password; then it is stored in format 2.
 */
function fakeServer({format = '2', storedFormat = 2} = {}) {
  const server = {posts: [], stored: storedFormat, alive: false};
  server.fetch = jest.fn(async (url, options = {}) => {
    const path = url.slice(SERVER.length);
    if (path === '/login' && options.method === 'POST') {
      const sent = new URLSearchParams(options.body);
      server.posts.push(Object.fromEntries(sent.entries()));
      if (sent.get('login_format') !== '2') {
        return respond(426, 'This ClipCascade server needs sign-in format 2.', url);
      }
      if (sent.get('password') !== CREDENTIAL) {
        return respond(200, '<html>Bad credentials</html>', SERVER + '/login?error');
      }
      if (server.stored === 1) {
        if (!sent.has('legacy_password')) {
          return respond(409, '{"error":"login_upgrade_required"}', url);
        }
        if (sent.get('legacy_password') !== DIGEST) {
          return respond(200, '<html>Bad credentials</html>', SERVER + '/login?error');
        }
        server.stored = 2;
      }
      server.alive = true;
      return respond(200, '<html>home</html>', SERVER + '/');
    }
    if (path === '/login') {
      return respond(200, page(format), url);
    }
    if (path === '/validate-session' && server.alive) {
      return respond(200, 'OK', url);
    }
    return respond(200, page(format), SERVER + '/login');
  });
  return server;
}

function memoryStore(initial = {}) {
  const settings = {...initial};
  return {
    settings,
    read: async key => settings[key] ?? null,
    save: async (key, value) => {
      settings[key] = value;
    },
  };
}

const signIn = (server, {legacy = null, store = memoryStore()} = {}) =>
  authenticateSession({
    fetchRequest: server.fetch,
    serverUrl: SERVER,
    username: 'alice',
    credential: CREDENTIAL,
    legacyCredential: legacy,
    movedAccounts: movedAccountsStore(store.read, store.save),
  });

describe('signing in', () => {
  test('the login page gives its CSRF token and sign-in format', () => {
    expect(parseLoginPage(page('2'))).toEqual({csrfToken: 'token-1', loginFormat: '2'});
    expect(parseLoginPage(page(null))).toEqual({csrfToken: 'token-1', loginFormat: ''});
  });

  test('a server without format 2 gets nothing', async () => {
    const server = fakeServer({format: null});
    await expect(signIn(server)).resolves.toEqual({
      ok: false,
      incompatible: true,
      message: SERVER_FORMAT_TOO_OLD,
    });
    expect(server.posts).toHaveLength(0);
  });

  test('a server with a newer format gets nothing', async () => {
    const server = fakeServer({format: '3'});
    await expect(signIn(server)).resolves.toMatchObject({
      ok: false,
      incompatible: true,
      message: newerFormatMessage('3'),
    });
    expect(server.posts).toHaveLength(0);
  });

  test('a format 2 account signs in with the credential and is remembered', async () => {
    const server = fakeServer();
    const store = memoryStore();
    await expect(signIn(server, {store})).resolves.toMatchObject({ok: true, moved: false});
    expect(server.posts).toEqual([
      {username: 'alice', password: CREDENTIAL, login_format: '2', _csrf: 'token-1'},
    ]);
    await expect(movedAccountsStore(store.read, store.save).has(SERVER, 'alice')).resolves.toBe(true);
  });

  test('a sign-in with the typed password moves a format 1 account once', async () => {
    const server = fakeServer({storedFormat: 1});
    const legacy = jest.fn(() => DIGEST);
    await expect(signIn(server, {legacy})).resolves.toMatchObject({ok: true, moved: true});
    expect(server.posts).toHaveLength(2);
    expect(server.posts[0].legacy_password).toBeUndefined();
    expect(server.posts[1].legacy_password).toBe(DIGEST);
    expect(server.stored).toBe(2);
    expect(legacy).toHaveBeenCalledTimes(1);
  });

  test('a wrong password does not move the account', async () => {
    const server = fakeServer({storedFormat: 1});
    await expect(signIn(server, {legacy: () => 'c'.repeat(128)})).resolves.toMatchObject({
      ok: false,
      badCredentials: true,
    });
    expect(server.stored).toBe(1);
  });

  test('a saved login never sends the format 1 value', async () => {
    const server = fakeServer({storedFormat: 1});
    await expect(signIn(server)).resolves.toEqual({
      ok: false,
      upgradeRequired: true,
      message: UPGRADE_NEEDS_PASSWORD,
    });
    expect(server.posts).toHaveLength(1);
  });

  test('an account this device already moved is never asked for it again', async () => {
    const server = fakeServer();
    const store = memoryStore();
    await signIn(server, {store});
    server.stored = 1; // say, the server was restored from an older backup
    const legacy = jest.fn(() => DIGEST);
    await expect(signIn(server, {legacy, store})).resolves.toEqual({
      ok: false,
      upgradeRefused: true,
      message: UPGRADE_REFUSED,
    });
    expect(legacy).not.toHaveBeenCalled();
    expect(server.posts.filter(post => post.legacy_password)).toHaveLength(0);
  });

  test('an old client request is answered with the server text', async () => {
    const server = fakeServer();
    server.fetch.mockImplementationOnce(async url => respond(200, page('2'), url));
    server.fetch.mockImplementationOnce(async url =>
      respond(426, 'This ClipCascade server needs sign-in format 2.', url),
    );
    await expect(signIn(server)).resolves.toEqual({
      ok: false,
      incompatible: true,
      message: 'This ClipCascade server needs sign-in format 2.',
    });
  });
});

describe('remembered accounts', () => {
  test('are told apart by server and username, not by URL spelling', async () => {
    const store = memoryStore();
    const accounts = movedAccountsStore(store.read, store.save);
    await accounts.add('HTTPS://Clip.Example.com/', 'alice');
    await expect(accounts.has('https://clip.example.com', 'alice')).resolves.toBe(true);
    await expect(accounts.has('https://clip.example.com', 'Alice')).resolves.toBe(false);
    await expect(accounts.has('https://other.example.com', 'alice')).resolves.toBe(false);
  });

  test('keep the most recent accounts only', async () => {
    const store = memoryStore();
    const accounts = movedAccountsStore(store.read, store.save);
    for (let i = 0; i < MOVED_ACCOUNTS_LIMIT + 5; i++) {
      await accounts.add(SERVER, `user${i}`);
    }
    expect(JSON.parse(store.settings[MOVED_ACCOUNTS_KEY])).toHaveLength(MOVED_ACCOUNTS_LIMIT);
    await expect(accounts.has(SERVER, 'user0')).resolves.toBe(false);
    await expect(accounts.has(SERVER, `user${MOVED_ACCOUNTS_LIMIT + 4}`)).resolves.toBe(true);
  });

  test('a damaged list counts as empty', async () => {
    const store = memoryStore({[MOVED_ACCOUNTS_KEY]: '{not json'});
    await expect(movedAccountsStore(store.read, store.save).has(SERVER, 'alice')).resolves.toBe(false);
  });
});

describe('logging in again with a saved login', () => {
  const SAVED = {username: 'alice', save_password: 'true', cipher_enabled: 'false'};
  const recover = (server, settings) => {
    const store = memoryStore(settings);
    return loginWithSavedCredentials({
      serverUrl: SERVER,
      fetchRequest: server.fetch,
      readSetting: store.read,
      saveSetting: store.save,
    });
  };

  test('a password saved by an older version signs out without contacting the server', async () => {
    const server = fakeServer();
    await expect(recover(server, {...SAVED, password: DIGEST})).resolves.toEqual({
      outcome: 'signedOut',
      message: OUTDATED_SAVED_LOGIN_NOTICE,
    });
    expect(server.fetch).not.toHaveBeenCalled();
  });

  test('a format 1 account signs out and asks for the password', async () => {
    const server = fakeServer({storedFormat: 1});
    await expect(recover(server, {...SAVED, password: CREDENTIAL})).resolves.toEqual({
      outcome: 'signedOut',
      message: signInAgainNotice(UPGRADE_NEEDS_PASSWORD),
    });
    expect(server.posts.filter(post => post.legacy_password)).toHaveLength(0);
  });

  test('a server without format 2 signs out with the reason', async () => {
    const server = fakeServer({format: null});
    await expect(recover(server, {...SAVED, password: CREDENTIAL})).resolves.toEqual({
      outcome: 'signedOut',
      message: signInAgainNotice(SERVER_FORMAT_TOO_OLD),
    });
    expect(server.posts).toHaveLength(0);
  });
});

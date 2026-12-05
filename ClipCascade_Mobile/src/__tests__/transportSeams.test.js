/**
 * @format
 */

import AsyncStorage from '@react-native-async-storage/async-storage';
import {DeviceEventEmitter, NativeModules} from 'react-native';
import * as Keychain from 'react-native-keychain';
import {
  BINARY_CONTENT_TYPE,
  LEGACY_CIPHERTEXT_REJECTED,
  MAX_RECEIVING_FRAGMENTS,
  classifyDataChannelMessage,
  classifyStompClipboardFrame,
  extractP2PEnvelope,
  isValidFragmentMetadata,
  wrapOutbound,
} from '../protocolV2';
import {validateWebSocketUrl} from '../networkPolicy';
import {discoverServer} from '../ServerDiscovery';
import {StompSocket} from '../StompSocket';
import {
  allowsP2PFragmentCount,
  p2pWireLimit,
  receiveCapabilityMessage,
} from '../TransferLimits';
import {clearSecrets, getSecret} from '../AsyncStorageManagement';

const UUID = '0f8fad5b-d9cb-469f-a165-70867728950e';

describe('STOMP frame classification', () => {
  test('a CCB1 binary frame is refused before its body is read', () => {
    const message = {
      headers: {'content-type': `${BINARY_CONTENT_TYPE};charset=binary`},
      get body() {
        throw new Error('binary body must not be read');
      },
    };
    expect(classifyStompClipboardFrame(message)).toEqual({kind: 'binary'});
  });

  test('a relay control frame never reaches the clipboard path', () => {
    const body = JSON.stringify({
      _cc_control: 'relay-recipients',
      payload: '{"v":2}',
      type: 'text',
    });
    expect(
      classifyStompClipboardFrame({headers: {}, body}),
    ).toEqual({kind: 'control'});
  });

  test('an inherited _cc_control does not make a frame a control', () => {
    const result = classifyStompClipboardFrame({
      headers: {},
      body: JSON.stringify({payload: '{}', type: 'text'}),
    });
    expect(result.kind).toBe('clipboard');
  });

  test('non-object JSON is invalid', () => {
    for (const body of ['not json', '[]', 'null', '"text"', '42']) {
      expect(classifyStompClipboardFrame({headers: {}, body}).kind).toBe(
        'invalid',
      );
    }
  });
});

describe('P2P data channel classification', () => {
  test('binary data channel messages are refused', () => {
    expect(classifyDataChannelMessage(new ArrayBuffer(8)).kind).toBe('binary');
    expect(classifyDataChannelMessage(new Uint8Array(8)).kind).toBe('binary');
  });

  test('keepalive, control and clipboard frames are told apart', () => {
    expect(
      classifyDataChannelMessage(receiveCapabilityMessage(null)).kind,
    ).toBe('keepalive');
    expect(
      classifyDataChannelMessage(JSON.stringify({_cc_control: 'x'})).kind,
    ).toBe('control');
    expect(
      classifyDataChannelMessage(JSON.stringify({payload: 'a', metadata: {}}))
        .kind,
    ).toBe('clipboard');
    expect(classifyDataChannelMessage('{').kind).toBe('invalid');
  });

  test('the keepalive does not advertise CCB1', () => {
    const message = JSON.parse(receiveCapabilityMessage(1024));
    expect(message.capabilities.transferFormats).toEqual([]);
    expect(message.capabilities.receiveLimitBytes).toBe(1024);
  });
});

describe('P2P envelope extraction', () => {
  test('a reassembled v2 envelope is returned', async () => {
    const envelope = await wrapOutbound({
      payload: 'hello',
      type: 'text',
      cipherEnabled: false,
      store: {device_id: 'peer', send_counter: 0},
    });
    expect(extractP2PEnvelope(JSON.stringify(envelope))).toEqual(envelope);
  });

  test('bare legacy blobs and plain strings are refused', () => {
    const legacy = JSON.stringify({nonce: 'a', ciphertext: 'b', tag: 'c'});
    for (const wire of [legacy, 'plain text', '{broken', '[1]', 42, null]) {
      expect(() => extractP2PEnvelope(wire)).toThrow(LEGACY_CIPHERTEXT_REJECTED);
    }
  });
});

describe('P2P fragment metadata', () => {
  const valid = {
    id: UUID,
    isFragmented: true,
    index: 0,
    totalFragments: 2,
  };

  test('accepts well-formed metadata', () => {
    expect(isValidFragmentMetadata(valid, 'abc', 15360)).toBe(true);
  });

  test('rejects prototype keys and malformed ids', () => {
    for (const id of ['__proto__', 'constructor', 'not-a-uuid', 7]) {
      expect(isValidFragmentMetadata({...valid, id}, 'abc', 15360)).toBe(false);
    }
  });

  test('rejects fragment counts that would size an allocation', () => {
    expect(
      isValidFragmentMetadata(
        {...valid, totalFragments: MAX_RECEIVING_FRAGMENTS + 1},
        'abc',
        15360,
      ),
    ).toBe(false);
    expect(
      isValidFragmentMetadata({...valid, totalFragments: 1e308}, 'abc', 15360),
    ).toBe(false);
    expect(
      isValidFragmentMetadata({...valid, index: 2}, 'abc', 15360),
    ).toBe(false);
  });

  test('rejects non-string or oversized payloads', () => {
    expect(isValidFragmentMetadata(valid, {}, 15360)).toBe(false);
    expect(isValidFragmentMetadata(valid, 'x'.repeat(9), 4)).toBe(false);
  });
});

describe.each([
  ['Node URL', () => global.URL],
  [
    "React Native's URL polyfill",
    () => {
      try {
        return require('react-native/Libraries/Blob/URL').URL;
      } catch {
        return global.URL;
      }
    },
  ],
])('validateWebSocketUrl under %s', (_name, getUrl) => {
  const NodeURL = global.URL;
  beforeAll(() => {
    global.URL = getUrl();
  });
  afterAll(() => {
    global.URL = NodeURL;
  });

  test('accepts the two endpoints on an allowed origin', () => {
    expect(validateWebSocketUrl('wss://clip.example.com/clipsocket')).toBe(
      'wss://clip.example.com/clipsocket',
    );
    expect(validateWebSocketUrl('ws://100.64.1.2:8080/p2psignaling')).toBe(
      'ws://100.64.1.2:8080/p2psignaling',
    );
    expect(validateWebSocketUrl('WSS://clip.example.com/clipsocket')).toBe(
      'wss://clip.example.com/clipsocket',
    );
  });

  test('refuses cleartext to a public host', () => {
    expect(() => validateWebSocketUrl('ws://example.com/clipsocket')).toThrow(
      /insecure HTTP/,
    );
    expect(() =>
      validateWebSocketUrl('ws://100.064.0.1/clipsocket'),
    ).toThrow(/Invalid server URL/);
  });

  test('refuses other schemes, paths, queries and credentials', () => {
    for (const url of [
      'https://clip.example.com/clipsocket',
      'wss://clip.example.com/',
      'wss://clip.example.com/other',
      'wss://clip.example.com/clipsocket?x=1',
      'wss://clip.example.com/clipsocket#x',
      'wss://user:pass@clip.example.com/clipsocket',
      'wss://clip.example.com\\@evil.com/clipsocket',
      '',
      null,
    ]) {
      expect(() => validateWebSocketUrl(url)).toThrow();
    }
  });
});

describe('server discovery respects the network policy', () => {
  const ok = body => ({ok: true, status: 200, json: async () => body});

  test('a stored public cleartext URL is refused before any request', async () => {
    const fetchRequest = jest.fn();
    await expect(
      discoverServer({server_url: 'http://example.com'}, fetchRequest),
    ).rejects.toThrow(/insecure HTTP/);
    expect(fetchRequest).not.toHaveBeenCalled();
  });

  test('the WebSocket URL is rebuilt from the validated origin', async () => {
    const fetchRequest = jest.fn(async url =>
      url.endsWith('/server-mode') ? ok({mode: 'P2S'}) : ok({maxsize: 1024}),
    );
    const result = await discoverServer(
      {
        server_url: 'https://clip.example.com/',
        websocket_url: 'ws://evil.example.com/clipsocket',
      },
      fetchRequest,
    );
    expect(result.websocket_url).toBe('wss://clip.example.com/clipsocket');
    expect(result.server_url).toBe('https://clip.example.com');
    expect(fetchRequest.mock.calls.map(([url]) => url)).toEqual([
      'https://clip.example.com/server-mode',
      'https://clip.example.com/max-size',
    ]);
  });

  test('the legacy 404 fallback ignores a stored WebSocket URL', async () => {
    const fetchRequest = jest.fn(async () => ({ok: false, status: 404}));
    const result = await discoverServer(
      {
        server_url: 'http://192.168.1.5:8080',
        server_mode: 'P2P',
        websocket_url: 'ws://evil.example.com/p2psignaling',
      },
      fetchRequest,
    );
    expect(result.websocket_url).toBe('ws://192.168.1.5:8080/p2psignaling');
  });
});

describe('native STOMP socket', () => {
  test('a URL outside the policy never reaches native code', () => {
    const bridge = {connectStompSocket: jest.fn()};
    expect(
      () => new StompSocket('ws://example.com/clipsocket', bridge, DeviceEventEmitter),
    ).toThrow(/insecure HTTP/);
    expect(
      () => new StompSocket('wss://example.com/elsewhere', bridge, DeviceEventEmitter),
    ).toThrow();
    expect(bridge.connectStompSocket).not.toHaveBeenCalled();
  });

  test('an allowed URL is passed through normalised', () => {
    const bridge = {connectStompSocket: jest.fn(), closeStompSocket: jest.fn()};
    const socket = new StompSocket(
      'WSS://clip.example.com/clipsocket',
      bridge,
      DeviceEventEmitter,
    );
    expect(bridge.connectStompSocket).toHaveBeenCalledWith(
      expect.any(Number),
      'wss://clip.example.com/clipsocket',
      expect.any(Array),
    );
    socket.terminate();
  });
});

describe('Keystore-wrapped rows from the upstream build', () => {
  beforeEach(async () => {
    await AsyncStorage.clear();
    Keychain.__store.clear();
    NativeModules.NativeBridgeModule.readProtectedValue.mockReset();
  });

  test('are unwrapped natively and moved into the keychain', async () => {
    await AsyncStorage.setItem(
      'hashed_password',
      JSON.stringify('keystore:v1:ciphertext'),
    );
    NativeModules.NativeBridgeModule.readProtectedValue.mockResolvedValue(
      'real-secret',
    );
    await expect(getSecret('hashed_password')).resolves.toBe('real-secret');
    expect(await AsyncStorage.getItem('hashed_password')).toBeNull();
    expect(
      Keychain.__store.get('ClipCascade/hashed_password').password,
    ).toBe('real-secret');
  });

  const WRAPPED = JSON.stringify('keystore:v1:ciphertext');
  const reader = () => NativeModules.NativeBridgeModule.readProtectedValue;
  const rejection = code => Object.assign(new Error('native failure'), {code});

  test('are dropped, never used as the secret, when they can never be read', async () => {
    const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
    await AsyncStorage.setItem('csrf_token', WRAPPED);
    reader().mockRejectedValue(rejection('PROTECTED_STORAGE_UNRECOVERABLE'));
    await expect(getSecret('csrf_token')).resolves.toBeNull();
    expect(await AsyncStorage.getItem('csrf_token')).toBeNull();
    expect(Keychain.__store.has('ClipCascade/csrf_token')).toBe(false);
    warn.mockRestore();
  });

  test('are kept after a transient failure and migrated by a later read', async () => {
    const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
    for (const failure of [
      rejection('PROTECTED_STORAGE_READ'),
      rejection(undefined),
      new Error('bridge is shutting down'),
      'not an error object',
    ]) {
      await AsyncStorage.setItem('hashed_password', WRAPPED);
      reader().mockReset();
      reader().mockRejectedValueOnce(failure);
      await expect(getSecret('hashed_password')).resolves.toBeNull();
      // The wrapped row is still there, and nothing reached the keychain.
      expect(await AsyncStorage.getItem('hashed_password')).toBe(WRAPPED);
      expect(Keychain.__store.has('ClipCascade/hashed_password')).toBe(false);

      reader().mockResolvedValueOnce('real-secret');
      await expect(getSecret('hashed_password')).resolves.toBe('real-secret');
      expect(await AsyncStorage.getItem('hashed_password')).toBeNull();
      expect(Keychain.__store.get('ClipCascade/hashed_password').password).toBe(
        'real-secret',
      );
      Keychain.__store.clear();
    }
    warn.mockRestore();
  });

  test('are kept when native code is unavailable or returns nothing', async () => {
    for (const answer of [null, undefined, '', 42]) {
      await AsyncStorage.setItem('password', WRAPPED);
      reader().mockReset();
      reader().mockResolvedValueOnce(answer);
      await expect(getSecret('password')).resolves.toBeNull();
      expect(await AsyncStorage.getItem('password')).toBe(WRAPPED);
    }
    const original = NativeModules.NativeBridgeModule.readProtectedValue;
    delete NativeModules.NativeBridgeModule.readProtectedValue;
    try {
      await expect(getSecret('password')).resolves.toBeNull();
      expect(await AsyncStorage.getItem('password')).toBe(WRAPPED);
    } finally {
      NativeModules.NativeBridgeModule.readProtectedValue = original;
    }
  });

  test('wrapped ciphertext is never returned or stored as the secret', async () => {
    await AsyncStorage.setItem('password', WRAPPED);
    reader().mockResolvedValueOnce('keystore:v1:still-wrapped');
    await expect(getSecret('password')).resolves.toBeNull();
    expect(await AsyncStorage.getItem('password')).toBeNull();
    expect(Keychain.__store.has('ClipCascade/password')).toBe(false);
  });

  test('a failure is logged without the stored value', async () => {
    const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
    await AsyncStorage.setItem('password', WRAPPED);
    reader().mockRejectedValueOnce(rejection('PROTECTED_STORAGE_READ'));
    await getSecret('password');
    const logged = JSON.stringify(warn.mock.calls);
    expect(logged).toContain('password');
    expect(logged).toContain('PROTECTED_STORAGE_READ');
    expect(logged).not.toContain('ciphertext');
    warn.mockRestore();
  });

  test('logout still clears a row that could not be unwrapped', async () => {
    const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
    await AsyncStorage.setItem('password', WRAPPED);
    reader().mockRejectedValue(rejection('PROTECTED_STORAGE_READ'));
    await expect(getSecret('password')).resolves.toBeNull();
    expect(await AsyncStorage.getItem('password')).toBe(WRAPPED);
    await clearSecrets();
    expect(await AsyncStorage.getItem('password')).toBeNull();
    warn.mockRestore();
  });
});

describe('P2P fragment count against the local receive limit', () => {
  const FRAGMENT_SIZE = 15360;

  test('an unlimited receiver accepts any count the protocol allows', () => {
    expect(p2pWireLimit(null)).toBeNull();
    expect(allowsP2PFragmentCount(null, MAX_RECEIVING_FRAGMENTS, FRAGMENT_SIZE)).toBe(true);
  });

  test('a sender within the limit is never refused', () => {
    const limit = 4 * 1024 * 1024;
    // Worst case for an honest sender: the largest wire for this limit, cut
    // into fragments that each lost three bytes to a character boundary.
    const fragments = Math.ceil(p2pWireLimit(limit) / (FRAGMENT_SIZE - 3));
    expect(allowsP2PFragmentCount(limit, fragments, FRAGMENT_SIZE)).toBe(true);
  });

  test('a count that cannot fit a small limit is refused before buffering', () => {
    expect(allowsP2PFragmentCount(1024, MAX_RECEIVING_FRAGMENTS, FRAGMENT_SIZE)).toBe(false);
    expect(allowsP2PFragmentCount(1024, 2, FRAGMENT_SIZE)).toBe(true);
  });
});

describe('update checks', () => {
  const load = () => {
    let checker;
    jest.isolateModules(() => {
      checker = require('../UpdateChecker');
    });
    return checker;
  };

  beforeEach(async () => {
    await AsyncStorage.clear();
    global.fetch = jest.fn(async () => ({
      ok: true,
      json: async () => ({android: '0.0.1'}),
    }));
  });

  test('nothing is requested while update notifications are off', async () => {
    await AsyncStorage.setItem('update_notifications', JSON.stringify('false'));
    const {checkForUpdates} = load();
    await checkForUpdates({force: true});
    expect(global.fetch).not.toHaveBeenCalled();
  });

  test('the version manifest and release page belong to this project', async () => {
    const {checkForUpdates, RELEASE_URL} = load();
    await checkForUpdates({force: true});
    expect(global.fetch).toHaveBeenCalledTimes(1);
    expect(global.fetch.mock.calls[0][0]).toBe(
      'https://raw.githubusercontent.com/Sathvik-Rao/ClipCascade/main/version.json',
    );
    expect(RELEASE_URL).toBe('https://github.com/Sathvik-Rao/ClipCascade/releases/latest');
  });
});

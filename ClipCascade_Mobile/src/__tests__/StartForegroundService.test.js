/**
 * Drives the real foreground service through mocked transports, so the receive
 * and send seams are checked where clipboard data actually enters and leaves.
 *
 * @format
 */

import crypto from 'crypto';
import {Buffer} from 'buffer';
import AsyncStorage from '@react-native-async-storage/async-storage';
import {DeviceEventEmitter, NativeModules} from 'react-native';
import notifee from '@notifee/react-native';
import AesGcmCrypto from 'react-native-aes-gcm-crypto';
import {RTCPeerConnection} from 'react-native-webrtc';
import {setDataInAsyncStorage} from '../AsyncStorageManagement';
import {buildTransportFrame, wrapOutbound} from '../protocolV2';
import {contentParts} from '../BinaryProtocol';

// Spy on the step that decodes inbound attachments (hashing goes through it).
jest.mock('../BinaryProtocol', () => {
  const actual = jest.requireActual('../BinaryProtocol');
  return {...actual, contentParts: jest.fn(actual.contentParts)};
});

jest.mock('@stomp/stompjs', () => {
  const clients = [];
  class Client {
    constructor(config) {
      Object.assign(this, config);
      this.connected = false;
      this.subscriptions = [];
      this.published = [];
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
    publish(frame) {
      this.published.push(frame);
    }
    async deactivate() {
      this.connected = false;
    }
  }
  return {Client, __clients: clients};
});

const KEY = crypto.randomBytes(32).toString('base64');
const UUID = '6f1c1d2e-3b4a-4c5d-8e6f-708192a3b4c5';
const bridge = NativeModules.NativeBridgeModule;

const waitFor = async (condition, timeout = 5000) => {
  const deadline = Date.now() + timeout;
  while (!condition()) {
    if (Date.now() > deadline) throw new Error('Timed out waiting for condition');
    await new Promise(resolve => setTimeout(resolve, 10));
  }
};
const settle = () => new Promise(resolve => setTimeout(resolve, 50));

const peerEnvelope = (payload, counter, deviceId = 'peer-device', type = 'text') =>
  wrapOutbound({
    payload,
    type,
    cipherEnabled: true,
    hashedPassword: KEY,
    store: {device_id: deviceId, send_counter: counter - 1},
  });

// The native service-run registry and the shared preference store.
let flags;
let currentRun;
let stopRequested;
const installBridge = () => {
  flags = {wsIsRunning: 'true'};
  currentRun = '';
  stopRequested = false;
  bridge.getServiceRunIdSync.mockImplementation(() => currentRun);
  bridge.requestServiceRunStopSync.mockImplementation(id => {
    if (id && id === currentRun) stopRequested = true;
  });
  bridge.claimServiceRunSync.mockImplementation(() => {
    currentRun = `run-${Date.now()}`;
    stopRequested = false;
    return currentRun;
  });
  bridge.activateServiceRunSync.mockImplementation(id => id === currentRun);
  bridge.isServiceRunCurrentSync.mockImplementation(
    id => id === currentRun && !stopRequested,
  );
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
  for (const [key, value] of Object.entries(settings)) {
    await setDataInAsyncStorage(key, value);
  }
  await setDataInAsyncStorage('wsIsRunning', 'true');
  await setDataInAsyncStorage('hashed_password', KEY);
  notifee.registerForegroundService.mockClear();
  const start = require('../StartForegroundService');
  const [started] = await start();
  expect(started).toBe(true);
  const runner = notifee.registerForegroundService.mock.calls[0][0];
  return runner({});
};

const stopService = async service => {
  flags.wsIsRunning = 'false';
  await AsyncStorage.setItem('wsIsRunning', JSON.stringify('false'));
  await service;
};

const installFetch = mode => {
  global.fetch = jest.fn(async url => {
    const json = url.endsWith('/server-mode')
      ? {mode}
      : url.endsWith('/max-size')
        ? {maxsize: 1048576}
        : url.endsWith('/stun-url')
          ? {url: 'stun:stun.example.com:3478'}
          : null;
    return json
      ? {ok: true, status: 200, json: async () => json}
      : {ok: false, status: 404, json: async () => ({}), text: async () => ''};
  });
};

describe('P2S service', () => {
  let service;
  let client;

  beforeAll(async () => {
    installFetch('P2S');
    service = startService({
      server_url: 'https://clip.example.com',
      server_mode: 'P2S',
      websocket_url: 'wss://clip.example.com/clipsocket',
      cipher_enabled: 'true',
      maxsize: '1048576',
      max_clipboard_size_local_limit_bytes: '1024',
    });
    const {__clients} = require('@stomp/stompjs');
    await waitFor(() => __clients[0]?.subscriptions.length === 1);
    client = __clients[0];
  });

  afterAll(async () => {
    await stopService(service);
  });

  const deliver = message => client.subscriptions[0].callback(message);

  beforeEach(() => {
    bridge.copyTextToClipboard.mockClear();
    AesGcmCrypto.decrypt.mockClear();
  });

  test('does not ask the relay for CCB1 or recipient updates', () => {
    expect(client.connectHeaders).not.toHaveProperty('x-clipcascade-binary');
    expect(client.connectHeaders).not.toHaveProperty(
      'x-clipcascade-recipient-updates',
    );
    expect(client.connectHeaders['x-clipcascade-no-self-echo']).toBe('true');
    expect(client.socket.url).toBe('wss://clip.example.com/clipsocket');
  });

  test('a protocol v2 frame reaches the clipboard', async () => {
    const envelope = await peerEnvelope('hello from p2s', 1);
    await deliver({
      headers: {'content-type': 'application/json'},
      body: JSON.stringify({
        ...buildTransportFrame(envelope, 'text'),
        metadata: {contentSizeBytes: 14},
      }),
    });
    await waitFor(() => bridge.copyTextToClipboard.mock.calls.length === 1);
    expect(bridge.copyTextToClipboard).toHaveBeenCalledWith('hello from p2s');
  });

  test('a binary frame is refused at the receive entry', async () => {
    const envelope = await peerEnvelope('binary bypass', 2);
    await deliver({
      headers: {'content-type': 'application/octet-stream'},
      isBinaryBody: true,
      binaryBody: new Uint8Array([1, 2, 3]),
      body: JSON.stringify(buildTransportFrame(envelope, 'text')),
    });
    await settle();
    expect(AesGcmCrypto.decrypt).not.toHaveBeenCalled();
    expect(bridge.copyTextToClipboard).not.toHaveBeenCalled();
    expect(flags.wsStatusMessage).toMatch(/Ignored a binary clipboard frame/);
  });

  test('a relay control frame is never decrypted or applied', async () => {
    const envelope = await peerEnvelope('smuggled in a control', 3);
    await deliver({
      headers: {},
      body: JSON.stringify({
        _cc_control: 'relay-recipients',
        ...buildTransportFrame(envelope, 'text'),
      }),
    });
    await settle();
    expect(AesGcmCrypto.decrypt).not.toHaveBeenCalled();
    expect(bridge.copyTextToClipboard).not.toHaveBeenCalled();
  });

  test('a legacy v1 frame is refused', async () => {
    const legacy = await AesGcmCrypto.encrypt('legacy text', false, KEY);
    await deliver({
      headers: {},
      body: JSON.stringify({
        payload: JSON.stringify({
          nonce: Buffer.from(legacy.iv, 'hex').toString('base64'),
          ciphertext: legacy.content,
          tag: Buffer.from(legacy.tag, 'hex').toString('base64'),
        }),
        type: 'text',
      }),
    });
    await waitFor(() => /Inbound message rejected/.test(flags.wsStatusMessage || ''));
    expect(bridge.copyTextToClipboard).not.toHaveBeenCalled();
  });

  test('a local copy is sent as a protocol v2 JSON frame', async () => {
    DeviceEventEmitter.emit('onClipboardChange', {
      content: 'outgoing text',
      type: 'text',
      clipboardRevision: '1',
      clipboardEcho: false,
    });
    await waitFor(() => client.published.length === 1);
    const [frame] = client.published;
    expect(frame.destination).toBe('/app/cliptext');
    expect(frame.binaryBody).toBeUndefined();
    expect(frame.headers?.['content-type']).toBeUndefined();
    const outer = JSON.parse(frame.body);
    expect(Object.keys(outer).sort()).toEqual(['metadata', 'payload', 'type']);
    const envelope = JSON.parse(outer.payload);
    expect(envelope.v).toBe(2);
    expect(envelope.counter).toBe(1);
    expect(JSON.parse(envelope.payload).bound).toBe(true);
  });

  test('an oversized inbound image is rejected before it is decoded', async () => {
    // No relay size hint: the check must run on the decrypted envelope.
    const image = crypto.randomBytes(4096).toString('base64');
    const envelope = await peerEnvelope(image, 20, 'peer-device', 'image');
    contentParts.mockClear();
    await deliver({
      headers: {},
      body: JSON.stringify(buildTransportFrame(envelope, 'image')),
    });
    await waitFor(() => /Inbound clipboard ignored: size \(4096 bytes\)/.test(flags.wsStatusMessage || ''));
    expect(AesGcmCrypto.decrypt).toHaveBeenCalled();
    expect(contentParts).not.toHaveBeenCalled();
    expect(bridge.copyBase64ImageToClipboardUsingCache).not.toHaveBeenCalled();
  });

  test('an inbound image within the limit is decoded and applied', async () => {
    const image = crypto.randomBytes(256).toString('base64');
    const envelope = await peerEnvelope(image, 21, 'peer-device', 'image');
    contentParts.mockClear();
    bridge.copyBase64ImageToClipboardUsingCache.mockClear();
    await deliver({
      headers: {},
      body: JSON.stringify(buildTransportFrame(envelope, 'image')),
    });
    await waitFor(() => bridge.copyBase64ImageToClipboardUsingCache.mock.calls.length === 1);
    expect(contentParts).toHaveBeenCalled();
  });

  test('inbound files with an unsafe name are refused', async () => {
    const files = JSON.stringify({'../escape.txt': Buffer.from('hi').toString('base64')});
    const envelope = await peerEnvelope(files, 22, 'peer-device', 'files');
    await deliver({
      headers: {},
      body: JSON.stringify(buildTransportFrame(envelope, 'files')),
    });
    await waitFor(() => /unsafe file name/.test(flags.wsStatusMessage || ''));
    expect(flags.filesAvailableToDownload).not.toBe('true');
  });

  test('a clipboard echo of our own write is not sent', async () => {
    DeviceEventEmitter.emit('onClipboardChange', {
      content: 'echoed text',
      type: 'text',
      clipboardRevision: '2',
      clipboardEcho: true,
    });
    await settle();
    expect(client.published).toHaveLength(1);
  });
});

describe('P2P service', () => {
  let service;
  let signaling;
  let channel;

  beforeAll(async () => {
    installFetch('P2P');
    const sockets = [];
    global.WebSocket = class {
      static OPEN = 1;
      constructor(url) {
        this.url = url;
        this.readyState = 0;
        this.sent = [];
        sockets.push(this);
      }
      send(data) {
        this.sent.push(data);
      }
      close() {
        this.readyState = 3;
      }
    };
    RTCPeerConnection.mockImplementation(() => ({
      createDataChannel: jest.fn(() => {
        channel = {
          readyState: 'open',
          bufferedAmount: 0,
          send: jest.fn(),
          close: jest.fn(),
        };
        return channel;
      }),
      createOffer: jest.fn(async () => ({type: 'offer', sdp: 'v=0'})),
      setLocalDescription: jest.fn(async function (description) {
        this.localDescription = description;
      }),
      addIceCandidate: jest.fn(),
      close: jest.fn(),
    }));
    service = startService({
      server_url: 'https://clip.example.com',
      server_mode: 'P2P',
      websocket_url: 'wss://clip.example.com/p2psignaling',
      cipher_enabled: 'true',
      maxsize: '-1',
      max_clipboard_size_local_limit_bytes: '1024',
    });
    await waitFor(() => sockets.length === 1);
    signaling = sockets[0];
    signaling.readyState = 1;
    await signaling.onopen();
    await signaling.onmessage({data: JSON.stringify({type: 'ASSIGNED_ID', peerId: 'a-local'})});
    await signaling.onmessage({
      data: JSON.stringify({type: 'PEER_LIST', peers: ['a-local', 'b-remote']}),
    });
    await waitFor(() => channel?.onmessage);
    await channel.onopen();
  });

  afterAll(async () => {
    await stopService(service);
  });

  const receive = data => channel.onmessage({data});

  beforeEach(() => {
    bridge.copyTextToClipboard.mockClear();
    AesGcmCrypto.decrypt.mockClear();
  });

  test('the signaling socket uses the validated URL', () => {
    expect(signaling.url).toBe('wss://clip.example.com/p2psignaling');
  });

  test('the keepalive does not advertise CCB1', () => {
    const keepalive = JSON.parse(channel.send.mock.calls[0][0]);
    expect(keepalive._cc_keepalive).toBe(true);
    expect(keepalive.capabilities.transferFormats).toEqual([]);
  });

  test('a fragmented protocol v2 envelope reaches the clipboard', async () => {
    const wire = JSON.stringify(await peerEnvelope('hello from p2p', 1));
    const half = Math.ceil(wire.length / 2);
    const parts = [wire.slice(0, half), wire.slice(half)];
    for (const [index, part] of parts.entries()) {
      await receive(
        JSON.stringify({
          payload: part,
          type: 'text',
          metadata: {id: UUID, isFragmented: true, index, totalFragments: 2, contentSizeBytes: 14},
        }),
      );
    }
    await waitFor(() => bridge.copyTextToClipboard.mock.calls.length === 1);
    expect(bridge.copyTextToClipboard).toHaveBeenCalledWith('hello from p2p');
  });

  test('a binary data channel frame is refused at the receive entry', async () => {
    await receive(new Uint8Array([0x63, 0x63, 0x62, 0x31]).buffer);
    await settle();
    expect(AesGcmCrypto.decrypt).not.toHaveBeenCalled();
    expect(bridge.copyTextToClipboard).not.toHaveBeenCalled();
  });

  test('a prototype key in fragment metadata is refused', async () => {
    const wire = JSON.stringify(await peerEnvelope('polluted', 2));
    await receive(
      JSON.stringify({
        payload: wire,
        type: 'text',
        metadata: {id: '__proto__', isFragmented: true, index: 0, totalFragments: 2},
      }),
    );
    await settle();
    expect({}.fragments).toBeUndefined();
    expect(Object.prototype.allowLegacyV1).toBeUndefined();
    expect(bridge.copyTextToClipboard).not.toHaveBeenCalled();
  });

  test('a bare legacy payload is refused even when complete', async () => {
    await receive(
      JSON.stringify({
        payload: 'plain legacy text',
        type: 'text',
        metadata: {id: UUID.replace('6f', '7f'), isFragmented: false, index: 0, totalFragments: 1},
      }),
    );
    await settle();
    expect(bridge.copyTextToClipboard).not.toHaveBeenCalled();
  });

  test('a replayed counter is refused', async () => {
    // Fresh content under an already-used sender counter.
    const wire = JSON.stringify(await peerEnvelope('replayed counter', 1));
    await receive(
      JSON.stringify({
        payload: wire,
        type: 'text',
        metadata: {id: UUID.replace('6f', '8f'), isFragmented: false, index: 0, totalFragments: 1},
      }),
    );
    await settle();
    expect(bridge.copyTextToClipboard).not.toHaveBeenCalled();
  });

  test('a local copy is sent as protocol v2 JSON, never binary', async () => {
    channel.send.mockClear();
    DeviceEventEmitter.emit('onClipboardChange', {
      content: 'outgoing p2p',
      type: 'text',
      clipboardRevision: '1',
      clipboardEcho: false,
    });
    await waitFor(() => channel.send.mock.calls.length === 1);
    const [data] = channel.send.mock.calls[0];
    expect(typeof data).toBe('string');
    const message = JSON.parse(data);
    expect(message.v).toBe(2);
    expect(message.metadata.isFragmented).toBe(false);
    const envelope = JSON.parse(message.payload);
    expect(envelope.v).toBe(2);
    expect(JSON.parse(envelope.payload).bound).toBe(true);
  });

  test('an unauthenticated first fragment leaves received files in place', async () => {
    const files = JSON.stringify({'kept.txt': Buffer.from('kept').toString('base64')});
    const wire = JSON.stringify(await peerEnvelope(files, 10, 'peer-device', 'files'));
    await receive(
      JSON.stringify({
        payload: wire,
        type: 'files',
        metadata: {id: UUID.replace('6f', '9f'), isFragmented: false, index: 0, totalFragments: 1},
      }),
    );
    await waitFor(() => flags.filesAvailableToDownload === 'true');

    // Opens a transfer that never authenticates.
    await receive(
      JSON.stringify({
        payload: 'not an envelope',
        type: 'files',
        metadata: {id: UUID.replace('6f', 'af'), isFragmented: true, index: 0, totalFragments: 2},
      }),
    );
    await settle();

    bridge.saveBase64Files = jest.fn(async () => 'saved');
    flags.downloadFiles = 'true';
    await waitFor(() => bridge.saveBase64Files.mock.calls.length === 1);
    expect(Object.keys(JSON.parse(bridge.saveBase64Files.mock.calls[0][1]))).toEqual(['kept.txt']);
  });

  test('a fragment count that cannot fit the local limit is refused', async () => {
    await receive(
      JSON.stringify({
        payload: 'x',
        type: 'text',
        metadata: {id: UUID.replace('6f', 'bf'), isFragmented: true, index: 0, totalFragments: 4096},
      }),
    );
    await waitFor(() => /4096 fragments cannot fit 1024 bytes/.test(flags.p2pStatusMessage || ''));
  });

  test('peer IDs from the signaling server are validated before use', async () => {
    const created = RTCPeerConnection.mock.calls.length;
    await signaling.onmessage({
      data: JSON.stringify({
        type: 'PEER_LIST',
        peers: ['a-local', 'b-remote', '__proto__', 'bad id!', {id: 1}],
      }),
    });
    await signaling.onmessage({
      data: JSON.stringify({type: 'OFFER', fromPeerId: '../x', offer: {type: 'offer', sdp: 'v=0'}}),
    });
    await settle();
    // Only "__proto__" is new and well-formed; it stays an ordinary table key.
    expect(RTCPeerConnection.mock.calls.length).toBe(created + 1);
    expect(flags.wsStatusMessage).toBe('✅ Connected');
    expect({}.signalingState).toBeUndefined();
  });
});


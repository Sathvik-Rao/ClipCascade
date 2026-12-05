/**
 * Field validation, replay eviction, the send-counter floor and the receive
 * timestamp of protocol v2.
 *
 * @format
 */

import crypto from 'crypto';
import {Buffer} from 'buffer';
import AesGcmCrypto from 'react-native-aes-gcm-crypto';
import {
  CLOCK_SKEW_MESSAGE,
  MAX_CLOCK_SKEW_MS,
  REPLAY_CACHE_MAX,
  ReplayCache,
  isClockSkewRejection,
  nextCounter,
  unwrapInbound,
  wrapOutbound,
} from '../protocolV2';

const KEY = crypto.randomBytes(32).toString('base64');

const wrap = (payload = 'clip', store) =>
  wrapOutbound({
    payload,
    type: 'text',
    cipherEnabled: true,
    hashedPassword: KEY,
    store: store ?? {device_id: 'sender', send_counter: 0},
  });

const unwrap = (body, extra) =>
  unwrapInbound({
    body,
    cipherEnabled: true,
    hashedPassword: KEY,
    replayCache: new ReplayCache(),
    ...extra,
  });

const withBlob = (envelope, change) => {
  const blob = JSON.parse(envelope.payload);
  change(blob);
  return {...envelope, payload: JSON.stringify(blob)};
};

describe('encrypted blob fields are checked before anything decodes them', () => {
  beforeEach(() => {
    AesGcmCrypto.decrypt.mockClear();
  });

  const bad = [
    ['nonce is an object claiming a huge length', b => (b.nonce = {length: 200000000})],
    ['tag is an object claiming a huge length', b => (b.tag = {length: 200000000})],
    ['ciphertext is an object', b => (b.ciphertext = {length: 200000000})],
    ['nonce is a number', b => (b.nonce = 12)],
    ['nonce is an array', b => (b.nonce = [1, 2, 3])],
    ['nonce is missing', b => delete b.nonce],
    ['tag is missing', b => delete b.tag],
    ['ciphertext is missing', b => delete b.ciphertext],
    ['ciphertext is empty', b => (b.ciphertext = '')],
    ['ciphertext is not base64', b => (b.ciphertext = '!!!')],
    ['ciphertext has a stray character', b => (b.ciphertext = 'AAA*')],
    ['ciphertext is URL-safe base64', b => (b.ciphertext = 'AA-_')],
    ['ciphertext contains whitespace', b => (b.ciphertext = 'AAAA\nAAAA')],
    ['ciphertext is not a multiple of four', b => (b.ciphertext = 'AAAAA')],
    ['ciphertext has three padding characters', b => (b.ciphertext = 'A===')],
    ['ciphertext has padding in the middle', b => (b.ciphertext = 'AA==AAAA')],
    ['nonce is not base64', b => (b.nonce = '****************')],
    ['nonce is 11 bytes', b => (b.nonce = Buffer.alloc(11).toString('base64'))],
    ['nonce is 17 bytes', b => (b.nonce = Buffer.alloc(17).toString('base64'))],
    ['nonce is 64 bytes', b => (b.nonce = Buffer.alloc(64).toString('base64'))],
    ['tag is 15 bytes', b => (b.tag = Buffer.alloc(15).toString('base64'))],
    ['tag is 17 bytes', b => (b.tag = Buffer.alloc(17).toString('base64'))],
    ['tag is 12 bytes', b => (b.tag = Buffer.alloc(12).toString('base64'))],
    ['tag is not base64', b => (b.tag = '!'.repeat(24))],
  ];

  test.each(bad)('rejects when %s', async (_name, change) => {
    const envelope = withBlob(await wrap(), change);
    await expect(unwrap(envelope)).rejects.toThrow(/Invalid/);
    expect(AesGcmCrypto.decrypt).not.toHaveBeenCalled();
  });

  test('a claimed 200 MB nonce is rejected without allocating it', async () => {
    const envelope = withBlob(await wrap(), b => (b.nonce = {length: 200000000}));
    const from = jest.spyOn(Buffer, 'from');
    const before = process.memoryUsage().arrayBuffers;
    const started = Date.now();
    await expect(unwrap(envelope)).rejects.toThrow(/Invalid/);
    expect(Date.now() - started).toBeLessThan(200);
    expect(process.memoryUsage().arrayBuffers - before).toBeLessThan(1024 * 1024);
    expect(from).not.toHaveBeenCalled();
    from.mockRestore();
  });

  test('the legacy path applies the same checks', async () => {
    const legacy = async change => {
      const blob = JSON.parse((await wrap()).payload);
      delete blob.bound;
      change(blob);
      return blob;
    };
    for (const [, change] of bad) {
      // v1 frame, opted in.
      await expect(
        unwrap({payload: JSON.stringify(await legacy(change))}, {allowLegacyV1: true}),
      ).rejects.toThrow(/Invalid/);
      // The same blob handed over already parsed.
      await expect(
        unwrap({payload: await legacy(change)}, {allowLegacyV1: true}),
      ).rejects.toThrow(/Invalid/);
      // Un-bound v2 frame, opted in.
      const envelope = await wrap();
      await expect(
        unwrap(
          {...envelope, payload: JSON.stringify(await legacy(change))},
          {allowLegacyV1: true},
        ),
      ).rejects.toThrow(/Invalid/);
    }
    expect(AesGcmCrypto.decrypt).not.toHaveBeenCalled();
  });

  test('a 16-byte nonce from an older desktop build is still accepted', async () => {
    const key = Buffer.from(KEY, 'base64');
    const iv = crypto.randomBytes(16);
    const ts = Date.now();
    const cipher = crypto.createCipheriv('aes-256-gcm', key, iv);
    const inner = JSON.stringify({t: 'text', d: 'old-desktop', c: 7, ts, p: 'hi'});
    const ciphertext = Buffer.concat([cipher.update(inner, 'utf8'), cipher.final()]);
    const envelope = {
      v: 2,
      type: 'text',
      senderDeviceId: 'old-desktop',
      counter: 7,
      ts,
      payload: JSON.stringify({
        nonce: iv.toString('base64'),
        ciphertext: ciphertext.toString('base64'),
        tag: cipher.getAuthTag().toString('base64'),
        bound: true,
      }),
    };
    await expect(unwrap(envelope)).resolves.toEqual({payload: 'hi', type: 'text'});
  });

  test('a valid envelope still decrypts', async () => {
    await expect(unwrap(await wrap('still works'))).resolves.toEqual({
      payload: 'still works',
      type: 'text',
    });
  });
});

describe('replay cache eviction', () => {
  test('evicts the lowest counter, so an out-of-order one cannot be replayed', () => {
    const cache = new ReplayCache(REPLAY_CACHE_MAX);
    expect(REPLAY_CACHE_MAX).toBe(2048);
    expect(cache.accept('a', 2)).toBe(true);
    expect(cache.accept('a', 1)).toBe(true);
    for (let counter = 3; counter <= 2049; counter++) {
      expect(cache.accept('a', counter)).toBe(true);
    }
    // 2 arrived first; evicting by insertion order would have dropped it
    // while it is still inside the window.
    expect(cache.accept('a', 2)).toBe(false);
    expect(cache.accept('a', 1)).toBe(false);
    expect(cache.senders.get('a').seen.size).toBe(2048);
  });

  test('keeps rejecting counters that fell out of the window', () => {
    const cache = new ReplayCache(4);
    for (const counter of [10, 11, 12, 13, 14]) {
      expect(cache.accept('a', counter)).toBe(true);
    }
    expect(cache.accept('a', 10)).toBe(false);
    expect(cache.accept('a', 9)).toBe(false);
    expect(cache.accept('a', 15)).toBe(true);
  });
});

describe('send counter floor', () => {
  const NOW = 1796342400000; // 2026-12-04

  const fresh = () => {
    let api;
    jest.isolateModules(() => {
      api = require('../protocolV2');
    });
    return api;
  };

  test('a lost counter restarts above anything issued before', () => {
    const {floorSendCounter} = fresh();
    const store = {device_id: 'd', send_counter: 0};
    expect(floorSendCounter(store, NOW)).toBe(NOW * 1000);
    expect(nextCounter(store)).toBe(NOW * 1000 + 1);
    expect(nextCounter(store)).toBe(NOW * 1000 + 2);
    expect(Number.isSafeInteger(NOW * 1000 + 2)).toBe(true);
  });

  test('a stored counter above the clock floor is kept', () => {
    const {floorSendCounter} = fresh();
    const store = {send_counter: NOW * 1000 + 500};
    expect(floorSendCounter(store, NOW)).toBe(NOW * 1000 + 500);
  });

  test('the clock is consulted once per runtime, so counters stay dense', () => {
    const {floorSendCounter, noteIssuedCounter} = fresh();
    const first = {send_counter: 41};
    floorSendCounter(first, NOW);
    const issued = nextCounter(first);
    noteIssuedCounter(issued);
    // A later service run in the same runtime, an hour on.
    const second = {send_counter: issued};
    expect(floorSendCounter(second, NOW + 3600000)).toBe(issued);
    expect(nextCounter(second)).toBe(issued + 1);
  });

  test('a later run cannot fall below a counter that was never persisted', () => {
    const {floorSendCounter, noteIssuedCounter} = fresh();
    const first = {send_counter: 0};
    floorSendCounter(first, NOW);
    nextCounter(first);
    const issued = nextCounter(first);
    noteIssuedCounter(issued);
    // Storage still holds the old value because the write was lost.
    const second = {send_counter: 0};
    expect(floorSendCounter(second, NOW)).toBe(issued);
    expect(nextCounter(second)).toBe(issued + 1);
  });

  test('a corrupt stored counter is replaced by the floor', () => {
    for (const stored of ['garbage', -5, 1.5, 2 ** 60, null, undefined]) {
      const {floorSendCounter} = fresh();
      const store = {send_counter: stored};
      expect(floorSendCounter(store, NOW)).toBe(NOW * 1000);
    }
  });

  test('a floored counter is accepted by a peer that saw the old ones', async () => {
    const {floorSendCounter} = fresh();
    const replayCache = new ReplayCache();
    const before = {device_id: 'phone', send_counter: 5000};
    await expect(unwrap(await wrap('a', before), {replayCache})).resolves.toBeTruthy();
    // The phone loses its data; without the floor it would restart at 1.
    const after = {device_id: 'phone', send_counter: 0};
    floorSendCounter(after);
    await expect(unwrap(await wrap('b', after), {replayCache})).resolves.toBeTruthy();
  });
});

describe('clock skew is judged at arrival', () => {
  test('a message that arrived in time is accepted however late it is checked', async () => {
    const envelope = await wrap('slow transfer');
    const arrived = envelope.ts + 1000;
    const clock = jest
      .spyOn(Date, 'now')
      .mockReturnValue(envelope.ts + MAX_CLOCK_SKEW_MS + 60000);
    try {
      await expect(unwrap(envelope, {receivedAt: arrived})).resolves.toMatchObject({
        payload: 'slow transfer',
      });
      // Without an arrival time the check falls back to the current clock.
      await expect(unwrap(envelope)).rejects.toThrow(CLOCK_SKEW_MESSAGE);
    } finally {
      clock.mockRestore();
    }
  });

  test('the window itself is unchanged', async () => {
    const envelope = await wrap();
    await expect(
      unwrap(envelope, {receivedAt: envelope.ts + MAX_CLOCK_SKEW_MS}),
    ).resolves.toBeTruthy();
    for (const receivedAt of [
      envelope.ts + MAX_CLOCK_SKEW_MS + 1,
      envelope.ts - MAX_CLOCK_SKEW_MS - 1,
    ]) {
      const rejection = await unwrap(envelope, {receivedAt}).catch(error => error);
      expect(isClockSkewRejection(rejection)).toBe(true);
    }
    expect(MAX_CLOCK_SKEW_MS).toBe(600000);
  });

  test('an inherited or invalid arrival time is ignored', async () => {
    const envelope = await wrap();
    const stale = envelope.ts - MAX_CLOCK_SKEW_MS * 2;
    // eslint-disable-next-line no-extend-native
    Object.prototype.receivedAt = stale;
    try {
      await expect(unwrap(envelope)).resolves.toBeTruthy();
    } finally {
      delete Object.prototype.receivedAt;
    }
    await expect(unwrap(envelope, {receivedAt: 'yesterday'})).resolves.toBeTruthy();
  });

  test('with encryption only a genuine new message reports skew', async () => {
    const outcome = (envelope, replayCache, receivedAt, hashedPassword = KEY) =>
      unwrapInbound({
        body: envelope,
        cipherEnabled: true,
        hashedPassword,
        replayCache,
        receivedAt,
      }).then(
        () => 'accepted',
        error => (isClockSkewRejection(error) ? 'skew' : 'refused'),
      );
    const replayCache = new ReplayCache();
    const envelope = await wrap('x', {device_id: 'dev', send_counter: 4});
    const late = envelope.ts + 11 * 60 * 1000;
    // Sent by a device whose clock is wrong: the user is told.
    expect(await outcome(envelope, replayCache, late)).toBe('skew');
    // Refused without being recorded, so it does not count as seen.
    expect(replayCache.wouldAccept('dev', envelope.counter)).toBe(true);
    // The relay replays a frame that was delivered earlier: refused, but not
    // reported as a clock problem.
    expect(await outcome(envelope, replayCache, envelope.ts)).toBe('accepted');
    expect(await outcome(envelope, replayCache, late)).toBe('refused');
    // An old timestamp on a frame that does not authenticate: the same.
    const next = await wrap('y', {device_id: 'dev', send_counter: 5});
    const forged = {...next, ts: envelope.ts - 11 * 60 * 1000};
    expect(await outcome(forged, replayCache, envelope.ts)).toBe('refused');
    const otherKey = crypto.randomBytes(32).toString('base64');
    expect(
      await outcome(next, new ReplayCache(), next.ts + 11 * 60 * 1000, otherKey),
    ).toBe('refused');
  });

  test('wrapped rejections are still recognised', () => {
    expect(
      isClockSkewRejection(new Error(`Inbound message rejected: ${CLOCK_SKEW_MESSAGE}`)),
    ).toBe(true);
    expect(isClockSkewRejection(new Error('Replay or stale counter rejected'))).toBe(false);
    expect(isClockSkewRejection(null)).toBe(false);
  });
});

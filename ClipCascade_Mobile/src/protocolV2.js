/**
 * E2E clipboard protocol v2 for mobile.
 * Envelope: { v, type, senderDeviceId, counter, ts, payload }
 * Crypto binds metadata by encrypting an inner object {t,d,c,ts,p} so
 * outer labels cannot be swapped without failing decrypt/verify.
 */

import AesGcmCrypto from 'react-native-aes-gcm-crypto';
import {Buffer} from 'buffer';

export const PROTOCOL_VERSION = 2;
export const REPLAY_CACHE_MAX = 2048;
export const MAX_TRACKED_SENDERS = 64;
export const MAX_CLOCK_SKEW_MS = 10 * 60 * 1000;
export const CLOCK_SKEW_MESSAGE = 'Message timestamp outside allowed skew';
// Shown to the user (once per run) when a message fails the skew check.
export const CLOCK_SKEW_NOTICE =
  'A clipboard update from another device was rejected because the ' +
  "devices' clocks differ by more than 10 minutes. Check the date and time " +
  'settings.';
export const SELF_ORIGINATED_MESSAGE = 'Ignoring self-originated message';
export const LEGACY_CIPHERTEXT_REJECTED =
  'Rejected legacy un-versioned payload (no replay or metadata binding). ' +
  'Upgrade all devices to 3.2.0+.';
export const BINARY_CONTENT_TYPE = 'application/octet-stream';

/**
 * Rejects duplicate (senderDeviceId, counter) pairs within a bounded window.
 *
 * The window is kept per sender: a shared window lets one sender's traffic
 * evict another's history, which would let a replayed message back in. Both
 * the per-sender window and the number of tracked senders are bounded so a
 * flood of unique device IDs cannot grow memory without limit.
 *
 * Callers must only admit senders whose message has already been
 * authenticated (see unwrapInbound); otherwise an unauthenticated peer can
 * both evict real entries and pin a victim's counter.
 */
export class ReplayCache {
  constructor(maxEntries = REPLAY_CACHE_MAX, maxSenders = MAX_TRACKED_SENDERS) {
    this.max = maxEntries;
    this.maxSenders = maxSenders;
    // senderDeviceId -> {seen: Map<counter, true>, last: number|null}
    this.senders = new Map();
  }

  static valid(senderDeviceId, counter) {
    return (
      Boolean(senderDeviceId) &&
      typeof counter === 'number' &&
      Number.isSafeInteger(counter) &&
      counter >= 1
    );
  }

  /** What accept() would answer, without recording anything. */
  wouldAccept(senderDeviceId, counter) {
    if (!ReplayCache.valid(senderDeviceId, counter)) {
      return false;
    }
    const entry = this.senders.get(senderDeviceId);
    if (!entry) {
      return true;
    }
    return (
      !entry.seen.has(counter) &&
      (entry.last == null || counter > entry.last - this.max)
    );
  }

  accept(senderDeviceId, counter) {
    if (!ReplayCache.valid(senderDeviceId, counter)) {
      return false;
    }

    let entry = this.senders.get(senderDeviceId);
    if (!entry) {
      entry = {seen: new Map(), last: null};
      this.senders.set(senderDeviceId, entry);
      while (this.senders.size > this.maxSenders) {
        this.senders.delete(this.senders.keys().next().value);
      }
    } else {
      // Refresh LRU position so active senders are not evicted first.
      this.senders.delete(senderDeviceId);
      this.senders.set(senderDeviceId, entry);
    }

    const seen = entry.seen;
    if (seen.has(counter)) {
      return false;
    }
    const last = entry.last;
    if (last != null && counter <= last - this.max) {
      return false;
    }

    seen.set(counter, true);
    // Evict the lowest counter, not the oldest insertion. With out-of-order
    // delivery the oldest insertion can still be inside the window, and
    // dropping it would let that counter be replayed. The lowest counter is
    // the first one the window check below rejects anyway.
    while (seen.size > this.max) {
      let lowest = Infinity;
      for (const key of seen.keys()) {
        if (key < lowest) {
          lowest = key;
        }
      }
      seen.delete(lowest);
    }
    if (last == null || counter > last) {
      entry.last = counter;
    }
    return true;
  }
}

export function ensureDeviceId(store) {
  if (!store.device_id) {
    store.device_id = generateUuid();
  }
  return store.device_id;
}

export function nextCounter(store) {
  const counter = (Number(store.send_counter) || 0) + 1;
  store.send_counter = counter;
  return counter;
}

// Send-counter floor, shared by everything that sends in this JS runtime.
let clockFloorApplied = false;
let highestIssuedCounter = 0;

/**
 * Raise a freshly loaded send counter so it cannot repeat one peers have
 * already seen.
 *
 * The stored counter can be lost or rolled back (cleared app data, a restored
 * backup, a write that never reached storage). Peers remember the highest
 * counter per device, so restarting from a lower value makes them drop
 * everything as a replay. The clock floor is applied once per JS runtime:
 * unix_ms * 1000 stays below 2^53 until about the year 2255 and is above any
 * counter a device could have reached by counting messages. Later calls in the
 * same runtime only keep the counter at or above the highest one issued, so
 * counters stay dense. Deriving every counter from the clock would space them
 * out and make reordered messages fall outside a receiver's replay window.
 */
export function floorSendCounter(store, nowMs = Date.now()) {
  const stored = Number(store.send_counter);
  let base = Number.isSafeInteger(stored) && stored > 0 ? stored : 0;
  base = Math.max(base, highestIssuedCounter);
  if (!clockFloorApplied) {
    clockFloorApplied = true;
    if (Number.isSafeInteger(nowMs) && nowMs > 0) {
      base = Math.max(base, nowMs * 1000);
    }
  }
  store.send_counter = base;
  highestIssuedCounter = base;
  return base;
}

/** Record a counter that has been issued, for floorSendCounter. */
export function noteIssuedCounter(counter) {
  if (Number.isSafeInteger(counter) && counter > highestIssuedCounter) {
    highestIssuedCounter = counter;
  }
}

// Unpadded-or-padded standard base64 only: no URL-safe alphabet, whitespace
// or stray characters. Checked with a plain loop so the cost is linear and
// independent of the regex engine, whatever the length.
function isStrictBase64(value) {
  if (typeof value !== 'string') {
    return false;
  }
  const length = value.length;
  if (length === 0 || length % 4 !== 0) {
    return false;
  }
  let end = length;
  if (value.charCodeAt(end - 1) === 0x3d) {
    end--;
    if (value.charCodeAt(end - 1) === 0x3d) {
      end--;
    }
  }
  for (let i = 0; i < end; i++) {
    const c = value.charCodeAt(i);
    const ok =
      (c >= 0x41 && c <= 0x5a) || // A-Z
      (c >= 0x61 && c <= 0x7a) || // a-z
      (c >= 0x30 && c <= 0x39) || // 0-9
      c === 0x2b || // +
      c === 0x2f; // /
    if (!ok) {
      return false;
    }
  }
  return true;
}

const base64ByteLength = value =>
  (value.length / 4) * 3 -
  (value.endsWith('==') ? 2 : value.endsWith('=') ? 1 : 0);

/**
 * Validate the fields of an encrypted blob and return what the native cipher
 * needs. None of these fields is authenticated yet, so they are checked for
 * type, alphabet and length before anything decodes them: a non-string would
 * make the buffer library allocate whatever "length" the sender claims, and
 * the iOS cipher module crashes on invalid base64.
 *
 * The nonce is 12 bytes today; 16 is still accepted from older desktop builds.
 * A GCM tag is 16 bytes. Node's GCM (and so the jest mock) verifies a truncated
 * tag against a prefix of the real one; the Android and iOS implementations do
 * not. Requiring the full tag makes all three agree.
 */
function readCipherBlob(blob) {
  if (blob === null || typeof blob !== 'object' || Array.isArray(blob)) {
    throw new Error('Encrypted payload must be a JSON object');
  }
  const {nonce, ciphertext, tag} = blob;
  if (
    !isStrictBase64(nonce) ||
    !isStrictBase64(ciphertext) ||
    !isStrictBase64(tag)
  ) {
    throw new Error('Invalid encrypted payload fields');
  }
  // Lengths are bounded before decoding: 24 characters cover 18 bytes.
  if (nonce.length > 24 || tag.length !== 24) {
    throw new Error('Invalid nonce or authentication tag');
  }
  const nonceBytes = base64ByteLength(nonce);
  if (nonceBytes < 12 || nonceBytes > 16 || base64ByteLength(tag) !== 16) {
    throw new Error('Invalid nonce or authentication tag');
  }
  return {
    ciphertext,
    nonceHex: Buffer.from(nonce, 'base64').toString('hex'),
    tagHex: Buffer.from(tag, 'base64').toString('hex'),
  };
}

function generateUuid() {
  // RFC4122-ish v4
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, c => {
    const r = (Math.random() * 16) | 0;
    const v = c === 'x' ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
}

/**
 * @param {{payload:string,type:string,cipherEnabled:boolean,hashedPassword?:string,store:object}} args
 */
export async function wrapOutbound({
  payload,
  type,
  cipherEnabled,
  hashedPassword,
  store,
}) {
  const deviceId = ensureDeviceId(store);
  const counter = nextCounter(store);
  const ts = Date.now();

  let wirePayload = payload;
  if (cipherEnabled) {
    if (!hashedPassword) {
      throw new Error('cipher enabled but no key');
    }
    // Bind metadata inside ciphertext (mobile AES-GCM has no AAD API).
    const inner = JSON.stringify({
      t: type,
      d: deviceId,
      c: counter,
      ts,
      p: payload,
    });
    const encrypted = await AesGcmCrypto.encrypt(inner, false, hashedPassword);
    wirePayload = JSON.stringify({
      nonce: Buffer.from(encrypted.iv, 'hex').toString('base64'),
      ciphertext: encrypted.content,
      tag: Buffer.from(encrypted.tag, 'hex').toString('base64'),
      bound: true,
    });
  }

  return {
    v: PROTOCOL_VERSION,
    type,
    senderDeviceId: deviceId,
    counter,
    ts,
    payload: wirePayload,
  };
}

/**
 * Wrap a v2 envelope in the outer frame the server relays.
 *
 * The server models a clipboard message as {payload, type, metadata} and
 * rebuilds the relayed copy from exactly those three fields, so any other
 * top-level key is dropped in transit. Serialising the envelope into `payload`
 * keeps it intact through every server, including versions that predate
 * protocol v2 — which is what most self-hosters are running. It is also what
 * the P2P transport has always done, so both transports now agree.
 *
 * Only the fields the server models are sent. It does not merely ignore extra
 * top-level keys — Jackson raises UnrecognizedPropertyException and the whole
 * message is dropped before the handler runs, which is why the flat envelope
 * did not just arrive looking like v1, it never arrived at all.
 */
export function buildTransportFrame(envelope, type) {
  return {
    payload: JSON.stringify(envelope),
    type,
  };
}

/**
 * Recover the v2 envelope from a relayed frame.
 *
 * Accepts a frame from buildTransportFrame, and also a flat envelope so the
 * client keeps working if a server ever carries the envelope fields itself.
 *
 * The outer frame's `type`/`metadata` are relay-controlled and deliberately not
 * returned: only the envelope reaches unwrapInbound, and only the type bound
 * inside the ciphertext is authoritative.
 */
export function extractTransportEnvelope(body) {
  if (!body || typeof body !== 'object') {
    throw new Error('Invalid clipboard frame');
  }

  if (body.v === PROTOCOL_VERSION && body.senderDeviceId !== undefined) {
    return body;
  }

  const payload = body.payload;
  if (typeof payload !== 'string') {
    throw new Error(
      `Clipboard frame has no string payload to unwrap (keys: ${Object.keys(
        body,
      )
        .sort()
        .join(',')})`,
    );
  }

  let envelope;
  try {
    envelope = JSON.parse(payload);
  } catch (e) {
    throw new Error(`Clipboard frame payload is not a v2 envelope: ${e.message}`);
  }

  if (
    !envelope ||
    typeof envelope !== 'object' ||
    Array.isArray(envelope) ||
    envelope.payload === undefined
  ) {
    throw new Error('Clipboard frame payload is not a v2 envelope');
  }
  return envelope;
}

/**
 * Recover the v2 envelope from a reassembled P2P wire string.
 *
 * Every current sender serialises a whole v2 envelope and fragments that, so
 * anything else is a pre-3.2.0 peer: a bare {nonce,ciphertext,tag} blob or a
 * plain string. Neither carries a counter, timestamp, or metadata binding, so
 * both are refused whether or not encryption is enabled.
 */
export function extractP2PEnvelope(wire) {
  if (typeof wire !== 'string' || !wire.startsWith('{')) {
    throw new Error(LEGACY_CIPHERTEXT_REJECTED);
  }
  let envelope;
  try {
    envelope = JSON.parse(wire);
  } catch {
    throw new Error(LEGACY_CIPHERTEXT_REJECTED);
  }
  if (
    !envelope ||
    typeof envelope !== 'object' ||
    Array.isArray(envelope) ||
    envelope.payload === undefined
  ) {
    throw new Error(LEGACY_CIPHERTEXT_REJECTED);
  }
  return envelope;
}

// Mirrors the desktop cap in p2p_manager.py. Without it, a peer sets
// totalFragments and the receiver allocates an array of that size before any
// authentication has happened.
export const MAX_RECEIVING_FRAGMENTS = 4096;
const UUID_RE =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/**
 * Validate peer-supplied P2P fragment metadata before it indexes anything or
 * sizes an allocation. Port of desktop's _is_valid_fragment_metadata.
 */
export function isValidFragmentMetadata(metadata, payload, fragmentSize) {
  if (!metadata || typeof metadata !== 'object' || Array.isArray(metadata)) {
    return false;
  }
  if (typeof metadata.id !== 'string' || !UUID_RE.test(metadata.id)) {
    return false;
  }
  if (typeof metadata.isFragmented !== 'boolean') {
    return false;
  }
  const {index, totalFragments} = metadata;
  if (!Number.isSafeInteger(index) || !Number.isSafeInteger(totalFragments)) {
    return false;
  }
  if (totalFragments < 1 || totalFragments > MAX_RECEIVING_FRAGMENTS) {
    return false;
  }
  if (index < 0 || index >= totalFragments) {
    return false;
  }
  const rawSize = metadata.combinedRawPayloadSizeInBytes ?? 0;
  if (!Number.isSafeInteger(rawSize) || rawSize < 0) {
    return false;
  }
  return typeof payload === 'string' && payload.length <= fragmentSize * 2;
}

// Peer IDs come from the signaling server and key the P2P peer tables.
const PEER_ID_RE = /^[A-Za-z0-9_-]{1,128}$/;
export const isValidPeerId = id => typeof id === 'string' && PEER_ID_RE.test(id);

export const isSelfOriginatedRejection = error =>
  error?.message === SELF_ORIGINATED_MESSAGE;

// Callers wrap the rejection in their own message, so match on the reason.
export const isClockSkewRejection = error =>
  typeof error?.message === 'string' &&
  error.message.includes(CLOCK_SKEW_MESSAGE);

const hasOwn = (object, key) =>
  Object.prototype.hasOwnProperty.call(object, key);

/**
 * Classify a STOMP MESSAGE frame from the clipboard subscription before any of
 * it is decrypted or applied.
 *
 * - "binary": a CCB1 frame. Its content is not wrapped in a v2 envelope, so
 *   accepting it would skip every v2 check. This client never advertises CCB1,
 *   so a conforming server never sends one; anything that does is refused.
 * - "control": a server-generated relay control ("_cc_control"). It carries no
 *   clipboard data and must never reach the clipboard path.
 * - "invalid": not a JSON object.
 * - "clipboard": a JSON frame for extractTransportEnvelope / unwrapInbound.
 *
 * @returns {{kind: 'binary'|'control'|'invalid'|'clipboard', body?: object}}
 */
export function classifyStompClipboardFrame(message) {
  const contentType = String(message?.headers?.['content-type'] ?? '')
    .split(';')[0]
    .trim()
    .toLowerCase();
  if (contentType === BINARY_CONTENT_TYPE) {
    return {kind: 'binary'};
  }
  let body;
  try {
    body = JSON.parse(message?.body);
  } catch {
    return {kind: 'invalid'};
  }
  if (!body || typeof body !== 'object' || Array.isArray(body)) {
    return {kind: 'invalid'};
  }
  if (hasOwn(body, '_cc_control')) {
    return {kind: 'control'};
  }
  return {kind: 'clipboard', body};
}

/**
 * Classify a P2P data channel message. Only JSON text is accepted: a binary
 * message is a CCB1 frame, which is not wrapped in a v2 envelope.
 *
 * @returns {{kind: 'binary'|'keepalive'|'control'|'invalid'|'clipboard', message?: object}}
 */
export function classifyDataChannelMessage(data) {
  if (typeof data !== 'string') {
    return {kind: 'binary'};
  }
  let message;
  try {
    message = JSON.parse(data);
  } catch {
    return {kind: 'invalid'};
  }
  if (!message || typeof message !== 'object' || Array.isArray(message)) {
    return {kind: 'invalid'};
  }
  if (message._cc_keepalive === true) {
    return {kind: 'keepalive', message};
  }
  if (hasOwn(message, '_cc_control')) {
    return {kind: 'control'};
  }
  return {kind: 'clipboard', message};
}

/**
 * `receivedAt` (unix ms) is when the message arrived. The timestamp is checked
 * against it rather than against the time the check happens to run, so a
 * fragmented transfer that takes longer than the skew window is still judged
 * by when it started arriving. Callers that omit it get the current time.
 *
 * @returns {Promise<{payload:string,type:string}>}
 */
export async function unwrapInbound(args) {
  const {body, cipherEnabled, hashedPassword, replayCache, localDeviceId} =
    args ?? {};

  // Read the legacy opt-in as an OWN property, and require exactly `true`.
  //
  // A destructuring default (`allowLegacyV1 = false`) fires only when the
  // property is `undefined`, and an inherited property is not undefined — so
  // anything able to write Object.prototype could switch this on for every
  // later call. That was reachable: the P2P fragment reassembler indexed a
  // plain object with an attacker-supplied key. The reassembler is fixed, and
  // this makes the flag unreachable from the prototype chain regardless.
  const allowLegacyV1 =
    Object.prototype.hasOwnProperty.call(args ?? {}, 'allowLegacyV1') &&
    args.allowLegacyV1 === true;
  // Own property only, for the same reason.
  const receivedAt =
    Object.prototype.hasOwnProperty.call(args ?? {}, 'receivedAt') &&
    Number.isSafeInteger(args.receivedAt)
      ? args.receivedAt
      : Date.now();

  if (!body || body.payload === undefined) {
    throw new Error('Invalid clipboard message');
  }

  const version = body.v ?? 1;
  // `??` treats an explicit null as absent, but Python's dict.get(k, default)
  // returns the null. That difference let `"type": null` pass the bound
  // metadata check on mobile while desktop rejected it, so match Python: only
  // a genuinely missing key falls back to "text".
  let type = body.type === undefined ? 'text' : body.type;
  let payload = body.payload;

  // v1 carries no counter, timestamp, or metadata binding, so accepting it
  // lets anyone who can inject into the transport strip the "v" field and
  // bypass every v2 protection. Refused unless the caller opts in (for mixed
  // fleets still running < 3.2.0).
  if (version === 1 || version == null) {
    if (!allowLegacyV1) {
      throw new Error(
        'Rejected legacy v1 message (no replay or metadata binding). ' +
          'Upgrade all devices to 3.2.0+, or enable allowLegacyV1.',
      );
    }
    if (cipherEnabled) {
      payload = await decryptLegacy(
        readCipherBlob(typeof payload === 'string' ? JSON.parse(payload) : payload),
        hashedPassword,
      );
    }
    return {payload, type};
  }

  if (version !== PROTOCOL_VERSION) {
    throw new Error(`Unsupported protocol version: ${version}`);
  }

  const sender = body.senderDeviceId;
  const counter = body.counter;
  const ts = body.ts;
  // Mirrors protocol_v2.py: the counter must be a positive safe integer and the
  // timestamp an integer. Without this the two sides disagree on what they will
  // accept, and a fractional or out-of-range counter reaches the replay cache.
  if (
    typeof sender !== 'string' ||
    !sender ||
    !Number.isSafeInteger(counter) ||
    counter < 1 ||
    !Number.isSafeInteger(ts)
  ) {
    throw new Error('Invalid v2 envelope metadata');
  }
  // A timestamp outside the window is always refused. With encryption on,
  // the refusal is reported as clock skew, which tells the user, only for a
  // message that authenticates and is not a replay: otherwise the relay could
  // raise that notice with any old or forged frame. Without encryption
  // nothing can be authenticated, so it is reported at once.
  const skewed = Math.abs(receivedAt - ts) > MAX_CLOCK_SKEW_MS;
  if (skewed && !cipherEnabled) {
    throw new Error(CLOCK_SKEW_MESSAGE);
  }
  if (localDeviceId && sender === localDeviceId) {
    throw new Error(SELF_ORIGINATED_MESSAGE);
  }

  if (cipherEnabled) {
    // Desktop requires a string here. Accepting an already-parsed object too
    // would mean the two runtimes admit different envelopes off the same wire.
    if (typeof payload !== 'string') {
      throw new Error('Encrypted payload must be a string');
    }
    const parsed = JSON.parse(payload);
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw new Error('Encrypted payload must be a JSON object');
    }
    // Validate the unauthenticated blob fields before either branch below
    // decodes them or hands them to native code.
    const blob = readCipherBlob(parsed);
    // "bound" travels outside the AEAD, so it is attacker-mutable. Treat
    // anything other than a bound envelope as legacy and refuse it by
    // default: honouring bound=false would let a tamperer skip the metadata
    // check and rewrite sender/counter/ts at will.
    if (parsed.bound === true || parsed.bound === 'true') {
      const plain = await AesGcmCrypto.decrypt(
        blob.ciphertext,
        hashedPassword,
        blob.nonceHex,
        blob.tagHex,
        false,
      );
      const inner = JSON.parse(plain);
      if (
        inner.t !== type ||
        inner.d !== sender ||
        inner.c !== counter ||
        inner.ts !== ts
      ) {
        throw new Error('Bound metadata mismatch (possible tampering)');
      }
      payload = inner.p;
      // Desktop requires a string; anything else would reach the clipboard
      // handlers as a different type on each runtime.
      if (typeof payload !== 'string') {
        throw new Error('Bound payload missing');
      }
    } else if (allowLegacyV1) {
      payload = await decryptLegacy(blob, hashedPassword);
    } else {
      throw new Error(
        'Rejected un-bound v2 ciphertext (metadata is not authenticated). ' +
          'Upgrade all devices to 3.2.0+, or enable allowLegacyV1.',
      );
    }
  }

  if (skewed) {
    if (replayCache && !replayCache.wouldAccept(sender, counter)) {
      throw new Error('Replay or stale counter rejected');
    }
    throw new Error(CLOCK_SKEW_MESSAGE);
  }

  // Admitted last: only a message that already authenticated under our key
  // may touch replay state. Doing this earlier lets an unauthenticated peer
  // evict real entries or pin a victim's counter to stall its traffic.
  if (replayCache && !replayCache.accept(sender, counter)) {
    throw new Error('Replay or stale counter rejected');
  }

  return {payload, type};
}

function decryptLegacy(blob, hashedPassword) {
  return AesGcmCrypto.decrypt(
    blob.ciphertext,
    hashedPassword,
    blob.nonceHex,
    blob.tagHex,
    false,
  );
}

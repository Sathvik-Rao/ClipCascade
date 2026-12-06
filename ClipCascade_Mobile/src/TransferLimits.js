export const validContentSize = value => Number.isSafeInteger(value) && value >= 0;

export function normalizeReceiveLimit(value) {
  if (value == null || value === '' || value === 'unlimited') return null;
  const number = typeof value === 'number' ? value : (/^[0-9]+$/.test(value) ? Number(value) : null);
  return validContentSize(number) ? number : null;
}

export const receiveLimitHeader = limit => limit == null ? 'unlimited' : String(limit);
export const allowsContentSize = (limit, size) => !validContentSize(limit) || !validContentSize(size) || size <= limit;
// Original bytes only. Keep the legacy P2P payload-size field separate so
// older receivers retain their existing behavior.
export const metadataContentSize = metadata => validContentSize(metadata?.contentSizeBytes) ? metadata.contentSizeBytes : null;

// Upper bound on the serialized P2P envelope that can carry `limit` original
// bytes. JSON escaping can grow text up to six times and encryption
// Base64-encodes that again, so eight times the content covers every content
// type; the allowance covers envelope fields and file names.
export const P2P_WIRE_ALLOWANCE_BYTES = 1024 * 1024;
export const p2pWireLimit = limit =>
  validContentSize(limit) ? limit * 8 + P2P_WIRE_ALLOWANCE_BYTES : null;

// Senders cut the wire into fragments of `fragmentSize` UTF-8 bytes and end
// each on a character boundary, so every fragment but the last carries at
// least fragmentSize - 3 bytes. A larger count cannot fit the local limit.
export function allowsP2PFragmentCount(limit, totalFragments, fragmentSize) {
  const wire = p2pWireLimit(limit);
  return wire == null || (totalFragments - 1) * (fragmentSize - 3) < wire;
}

// CCB1 content is not wrapped in a protocol v2 envelope, so this client does
// not advertise it: peers then send JSON, which carries the v2 envelope.
export function receiveCapabilityMessage(limit, transferFormats = []) {
  return JSON.stringify({_cc_keepalive: true, capabilities: {version: 1, transferFormats, receiveLimitBytes: limit}});
}

export function readReceiveCapability(message, limits, peer) {
  const capability = message?.capabilities;
  if (capability?.version !== 1 || !Object.prototype.hasOwnProperty.call(capability, 'receiveLimitBytes')) return;
  if (capability.receiveLimitBytes === null || validContentSize(capability.receiveLimitBytes)) {
    limits.set(peer, capability.receiveLimitBytes);
  }
}

export function base64ContentSize(encoded) {
  let length = encoded.length;
  const whitespace = /\s+/g;
  let match;
  while ((match = whitespace.exec(encoded)) !== null) length -= match[0].length;
  let padding = 0;
  for (let end = encoded.length - 1; end >= 0; end--) {
    const char = encoded[end];
    if (char === '=') padding++;
    else if (!/\s/.test(char)) break;
  }
  return Math.floor(length / 4) * 3 - padding;
}

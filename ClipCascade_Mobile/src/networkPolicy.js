/**
 * Client-side server URL policy, kept identical to the desktop client.
 *
 * A server URL is `http(s)://host[:port]` with an optional trailing slash and
 * nothing else. Cleartext HTTP is allowed only for loopback, RFC1918,
 * Tailscale CGNAT (100.64/10), `localhost` and MagicDNS names under `ts.net`.
 *
 * The decision is made on the raw string with a strict grammar, never on the
 * result of a URL parser. Parsers disagree about what the host is: React
 * Native's regex URL polyfill keeps a backslash in `hostname`, so
 * `http://evil.com\.ts.net` looked like a MagicDNS name here, while OkHttp
 * treats the backslash as the end of the authority and connects to evil.com
 * in cleartext. A string the grammar accepts has only one possible reading.
 */

// Scheme, host and optional port only. The host class excludes every
// character that could start userinfo, a path, a query or a fragment, as well
// as backslash, percent, whitespace, control characters and non-ASCII.
const SERVER_URL = /^(https?):\/\/([A-Za-z0-9.-]+)(?::([0-9]+))?\/?$/i;
// Only ASCII whitespace is trimmed, on both clients. trim() and Python's
// str.strip() each remove a different set of Unicode spaces, so the same
// pasted text was accepted on one client and refused on the other.
const EDGE_WHITESPACE = /^[ \t\n\v\f\r]+|[ \t\n\v\f\r]+$/g;
export const trimEdges = text => text.replace(EDGE_WHITESPACE, '');
const DNS_LABEL = /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/;
const NUMERIC_LABEL = /^[0-9]+$/;
// Each octet must be plain decimal with no leading zero. A leading zero is
// ambiguous: JS Number('064') is 64, but a WHATWG parser reads it as octal 52,
// so "100.064.0.1" would pass as Tailscale CGNAT here while the connection
// goes to the public 100.52.0.1.
const IPV4_OCTET = /^(?:0|[1-9][0-9]{0,2})$/;
const PORT = /^[1-9][0-9]{0,4}$/;

/**
 * Parse a host against the grammar: a DNS name or a dotted-decimal IPv4
 * address. IPv6 literals are not supported on mobile.
 *
 * @returns {{host: string, ipv4: number[]|null}|null} lowercase host, or null
 */
function parseHost(value) {
  if (typeof value !== 'string' || value.length === 0 || value.length > 253) {
    return null;
  }
  const labels = value.split('.');
  // An empty label covers a leading, trailing or doubled dot.
  if (!labels.every(label => DNS_LABEL.test(label))) {
    return null;
  }
  if (labels.every(label => NUMERIC_LABEL.test(label))) {
    // An all-numeric host is an address. Anything that is not four plain
    // octets (short forms such as "127.1", leading zeros, values over 255) is
    // read differently by different stacks, so it is refused outright.
    if (labels.length !== 4 || !labels.every(label => IPV4_OCTET.test(label))) {
      return null;
    }
    const octets = labels.map(Number);
    if (!octets.every(octet => octet <= 255)) {
      return null;
    }
    return {host: value, ipv4: octets};
  }
  return {host: value.toLowerCase(), ipv4: null};
}

function isPrivateOrMesh({host, ipv4}) {
  if (ipv4) {
    const [a, b] = ipv4;
    return (
      a === 127 || // loopback 127.0.0.0/8
      a === 10 || // RFC1918 10.0.0.0/8
      (a === 172 && b >= 16 && b <= 31) || // RFC1918 172.16.0.0/12
      (a === 192 && b === 168) || // RFC1918 192.168.0.0/16
      (a === 100 && b >= 64 && b <= 127) // Tailscale CGNAT 100.64.0.0/10
    );
    // Link-local 169.254.0.0/16 is deliberately not here: it holds cloud
    // metadata services and is never a ClipCascade server address.
  }
  if (host === 'localhost' || host.endsWith('.localhost')) {
    return true;
  }
  // Only MagicDNS names under the apex, never the public apex itself.
  return host.endsWith('.ts.net');
}

/** Whether cleartext HTTP may be used for this host. */
export function isPrivateOrMeshHost(host) {
  const parsed = parseHost(host);
  return parsed !== null && isPrivateOrMesh(parsed);
}

/**
 * @param {string} inputUrl
 * @returns {string} the normalised URL: lowercase scheme and host, no slash
 * @throws {Error}
 */
export function validateServerUrl(inputUrl) {
  if (!inputUrl || typeof inputUrl !== 'string') {
    throw new Error('Invalid URL provided');
  }
  const match = SERVER_URL.exec(trimEdges(inputUrl));
  const parsed = match && parseHost(match[2]);
  const port = match ? match[3] : undefined;
  if (
    !parsed ||
    (port !== undefined && (!PORT.test(port) || Number(port) > 65535))
  ) {
    throw new Error(
      'Invalid server URL. Use http(s)://host[:port] with no path, ' +
        'credentials, query or fragment.',
    );
  }
  const scheme = match[1].toLowerCase();
  if (scheme === 'http' && !isPrivateOrMesh(parsed)) {
    throw new Error(
      'Refusing insecure HTTP for non-private server. Use HTTPS, a Tailscale/LAN address (100.x / *.ts.net / RFC1918), or enable cleartext only on private mesh.',
    );
  }
  return `${scheme}://${parsed.host}${port === undefined ? '' : ':' + port}`;
}

// The only WebSocket endpoints a ClipCascade server exposes. A server URL may
// not carry a path (validateServerUrl), so a WebSocket URL is always the
// validated origin plus exactly one of these.
export const WEBSOCKET_ENDPOINTS = ['/clipsocket', '/p2psignaling'];

/**
 * Apply the same cleartext policy to a WebSocket URL before a socket is opened.
 *
 * The WebSocket URL is derived from the server URL, but it is also stored and
 * handed to native code on its own, so it is re-checked at the point of use
 * rather than trusted because an earlier step produced it.
 *
 * @param {string} inputUrl
 * @returns {string} the normalised ws:// or wss:// URL
 * @throws {Error}
 */
export function validateWebSocketUrl(inputUrl) {
  if (!inputUrl || typeof inputUrl !== 'string') {
    throw new Error('Invalid WebSocket URL');
  }
  const match = /^(wss?):\/\/([^/?#\\\s]+)(\/[^?#\s]*)?$/i.exec(
    trimEdges(inputUrl),
  );
  if (!match) {
    throw new Error('Invalid WebSocket URL');
  }
  const secure = match[1].toLowerCase() === 'wss';
  const path = match[3] || '';
  if (!WEBSOCKET_ENDPOINTS.includes(path)) {
    throw new Error('WebSocket URL must point to a ClipCascade endpoint');
  }
  const origin = validateServerUrl(`${secure ? 'https' : 'http'}://${match[2]}`);
  return origin.replace(/^http/, 'ws') + path;
}

// Hosts a donation link from the remote project metadata may open.
export const DONATE_HOSTS = new Set([
  'github.com',
  'buymeacoffee.com',
  'ko-fi.com',
  'paypal.com',
  'www.paypal.com',
  'liberapay.com',
  'patreon.com',
  'opencollective.com',
]);

/**
 * Return the donation URL from remote metadata only when it is an https link
 * to an allowlisted host, otherwise null. Parsed with a strict pattern rather
 * than React Native's URL polyfill: no credentials, port, or backslash may
 * appear before the path, so the host checked is the host Android opens.
 *
 * @param {unknown} value
 * @returns {string|null}
 */
export function allowedDonateUrl(value) {
  if (typeof value !== 'string') {
    return null;
  }
  const match = /^https:\/\/([A-Za-z0-9.-]+)(?:[/?#][^\s\\]*)?$/.exec(value);
  if (!match || !DONATE_HOSTS.has(match[1].toLowerCase())) {
    return null;
  }
  return value;
}

/**
 * Server URL grammar and cleartext allow-list. The vectors are shared with the
 * desktop client, which must accept and reject exactly the same strings
 * (bracketed IPv6 literals excepted: mobile refuses them all).
 *
 * @format
 */

import {
  isPrivateOrMeshHost,
  validateServerUrl,
  validateWebSocketUrl,
} from '../networkPolicy';
import {discoverServer} from '../ServerDiscovery';

const REJECT = [
  'http://evil.com\\.ts.net',
  'http://8.8.8.8\\.localhost',
  'http://evil.com%5C.ts.net',
  'http://a.ts.net@evil.com',
  'http://evil.com/.ts.net',
  'http://evil.com#.ts.net',
  'http://evil.com?.ts.net',
  'http://evil.com .ts.net',
  'http://evil.com\t.ts.net',
  'http://ｅvil.ts.net', // fullwidth "e"
  'http://169.254.169.254',
  'http://0.0.0.0',
  'http://198.18.0.5',
  'http://240.0.0.1',
  'http://[fe80::1]',
  'http://[2001:db8::1]',
  'http://[::ffff:8.8.8.8]',
  'http://192.168.1.010',
  'http://10.0.0.5:0',
  'http://10.0.0.5:65536',
  'http://evil.com.',
  // Only ASCII whitespace is trimmed: a byte order mark, NEL, a separator
  // control or a no-break space at either end is refused by both clients.
  '\ufeffhttp://10.0.0.5:8080',
  'http://10.0.0.5:8080\u0085',
  'http://10.0.0.5:8080\u001c',
  '\u00a0http://10.0.0.5:8080',
  'http://10.0.0.5:8080\u2028',
];

// Not in the shared list, but the same classes of input.
const REJECT_MORE = [
  // Mobile has no IPv6 literal support, private or not.
  'http://[fd7a:115c:a1e0::1]:8080',
  'http://[::1]:8080',
  'https://[2001:db8::1]',
  // The backslash trick must fail for HTTPS and the WebSocket origin too.
  'https://clip.example.com\\@evil.com',
  'http://10.0.0.5\\@evil.com',
  'http://10.0.0.5:8080\\@evil.com',
  'http://localhost\\.evil.com',
  // Userinfo, paths, queries and fragments.
  'http://user:pass@10.0.0.5:8080',
  'http://10.0.0.5:8080/path',
  'http://10.0.0.5:8080//',
  'http://10.0.0.5:8080/?x=1',
  'http://10.0.0.5:8080/#x',
  'https://clip.example.com/login',
  // Percent-encoding and embedded whitespace or controls.
  'http://10.0.0.5%2eevil.com',
  'http://10.0.0.5\n.evil.com',
  'http://10.0.0.5\r\nHost: evil.com',
  'http://10.0.0.5\u0000.evil.com',
  'http://10.0.0 .5',
  // Ambiguous or malformed addresses.
  'http://127.1',
  'http://2130706433',
  'http://10.0.0.256',
  'http://10.0.0.5.6',
  'http://010.0.0.5',
  'http://0x0a.0.0.5',
  'http://10.0.0.5:080',
  'http://10.0.0.5:',
  'http://10.0.0.5:8080:8080',
  'http://10.0.0.5:99999999999999999999',
  // Malformed names.
  'http://.ts.net',
  'http://ts.net',
  'http://-box.ts.net',
  'http://box-.ts.net',
  'http://box..ts.net',
  'http://localhost.',
  'http://box_1.ts.net',
  `http://${'a'.repeat(64)}.ts.net`,
  `http://${'a.'.repeat(126)}ts.net`, // 259 characters
  'http://bücher.ts.net',
  // Public cleartext and near misses of the allow-list.
  'http://example.com',
  'http://8.8.8.8',
  'http://100.63.255.255',
  'http://100.128.0.1',
  'http://172.15.0.1',
  'http://172.32.0.1',
  'http://192.169.0.1',
  'http://evilts.net',
  'http://box.ts.net.evil.com',
  'http://notlocalhost',
  'http://224.0.0.1',
  'http://255.255.255.255',
  'http://192.0.2.1',
  // Other schemes and shapes.
  'ftp://10.0.0.5',
  'ws://10.0.0.5:8080',
  'file:///etc/passwd',
  'javascript:alert(1)',
  '//10.0.0.5:8080',
  '10.0.0.5:8080',
  'http:/10.0.0.5',
  'http:10.0.0.5',
  'http://',
  'https://',
  '',
  '   ',
  null,
  undefined,
  42,
  {toString: () => 'http://10.0.0.5'},
];

const ACCEPT = [
  ['http://100.90.78.115:8080', 'http://100.90.78.115:8080'],
  ['http://10.0.0.5:8080/', 'http://10.0.0.5:8080'],
  ['http://dalresin.tail1234.ts.net:8080', 'http://dalresin.tail1234.ts.net:8080'],
  ['http://localhost:8080', 'http://localhost:8080'],
  ['HTTP://LocalHost:8080', 'http://localhost:8080'],
  ['https://clip.example.com', 'https://clip.example.com'],
  ['https://clip.example.com:8443/', 'https://clip.example.com:8443'],
  [' \t\r\n\v\fhttp://10.0.0.5:8080/ \t\r\n\v\f', 'http://10.0.0.5:8080'],
  // Further cases.
  ['  http://192.168.1.5:8080  ', 'http://192.168.1.5:8080'],
  ['http://127.0.0.1', 'http://127.0.0.1'],
  ['http://172.16.0.1:1', 'http://172.16.0.1:1'],
  ['http://172.31.255.255:65535', 'http://172.31.255.255:65535'],
  ['http://100.64.0.0', 'http://100.64.0.0'],
  ['http://100.127.255.255', 'http://100.127.255.255'],
  ['http://app.localhost', 'http://app.localhost'],
  ['http://Box.Tail-Net.TS.NET', 'http://box.tail-net.ts.net'],
  ['HTTPS://Clip.Example.COM', 'https://clip.example.com'],
  ['https://8.8.8.8', 'https://8.8.8.8'],
  ['https://169.254.169.254', 'https://169.254.169.254'],
  ['https://xn--bcher-kva.example', 'https://xn--bcher-kva.example'],
  [`https://${'a'.repeat(63)}.example`, `https://${'a'.repeat(63)}.example`],
];

const NodeURL = global.URL;
const parsers = [
  ['Node URL', () => NodeURL],
  // The parser that ships on device. Its hostname keeps a backslash, which is
  // how the old check was fooled while this suite, on Node's parser, passed.
  [
    "React Native's URL polyfill",
    () => require('react-native/Libraries/Blob/URL').URL,
  ],
];

describe.each(parsers)('server URL policy under %s', (_name, getUrl) => {
  beforeAll(() => {
    global.URL = getUrl();
  });
  afterAll(() => {
    global.URL = NodeURL;
  });

  test('the intended parser is installed', () => {
    expect(global.URL).toBe(getUrl());
    expect(typeof global.URL).toBe('function');
  });

  test.each(REJECT.map(url => [JSON.stringify(url), url]))(
    'rejects %s',
    (_label, url) => {
      expect(() => validateServerUrl(url)).toThrow();
    },
  );

  test.each(REJECT_MORE.map(url => [JSON.stringify(String(url)), url]))(
    'also rejects %s',
    (_label, url) => {
      expect(() => validateServerUrl(url)).toThrow();
    },
  );

  test.each(ACCEPT)('accepts %s', (url, normalised) => {
    expect(validateServerUrl(url)).toBe(normalised);
    // A normalised URL is a fixed point.
    expect(validateServerUrl(normalised)).toBe(normalised);
  });

  test('bad syntax and public cleartext are told apart', () => {
    expect(() => validateServerUrl('http://evil.com\\.ts.net')).toThrow(
      /Invalid server URL/,
    );
    expect(() => validateServerUrl('http://169.254.169.254')).toThrow(
      /insecure HTTP/,
    );
  });

  test('the WebSocket check applies the same grammar to its origin', () => {
    for (const url of [
      'ws://evil.com\\.ts.net/clipsocket',
      'ws://evil.com%5C.ts.net/clipsocket',
      'ws://a.ts.net@evil.com/clipsocket',
      'ws://169.254.169.254/clipsocket',
      'ws://192.168.1.010/clipsocket',
      'ws://10.0.0.5:0/clipsocket',
      'ws://[::1]:8080/clipsocket',
      'wss://clip.example.com./clipsocket',
    ]) {
      expect(() => validateWebSocketUrl(url)).toThrow();
    }
    expect(validateWebSocketUrl('WS://Box.TS.net:8080/clipsocket')).toBe(
      'ws://box.ts.net:8080/clipsocket',
    );
  });

  test('a stored backslash URL never reaches the network', async () => {
    const fetchRequest = jest.fn();
    for (const server_url of REJECT.slice(0, 10)) {
      await expect(discoverServer({server_url}, fetchRequest)).rejects.toThrow();
    }
    expect(fetchRequest).not.toHaveBeenCalled();
  });
});

describe('cleartext allow-list', () => {
  test('link-local is not private', () => {
    expect(isPrivateOrMeshHost('169.254.0.1')).toBe(false);
    expect(isPrivateOrMeshHost('169.254.169.254')).toBe(false);
  });

  test('a host that is not well formed is never private', () => {
    for (const host of [
      'evil.com\\.ts.net',
      '8.8.8.8\\.localhost',
      '.ts.net',
      'localhost.',
      'box.ts.net.',
      '127.1',
      '10.0.0.256',
      '',
      null,
      undefined,
      42,
    ]) {
      expect(isPrivateOrMeshHost(host)).toBe(false);
    }
  });

  test('names are compared case-insensitively', () => {
    expect(isPrivateOrMeshHost('LOCALHOST')).toBe(true);
    expect(isPrivateOrMeshHost('Box.TS.Net')).toBe(true);
  });
});

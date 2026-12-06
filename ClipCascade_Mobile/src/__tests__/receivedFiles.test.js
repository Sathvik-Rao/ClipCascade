/**
 * Received file names: the sanitising rules shared with the desktop client,
 * the per-transfer file cap and collision handling.
 *
 * @format
 */

import {Buffer} from 'buffer';
import {
  MAX_TRANSFER_FILES,
  assertInboundFileBatch,
  planReceivedFileNames,
  sanitizeFileName,
  utf8ByteLength,
} from '../ReceivedFiles';

const bytes = text => Buffer.byteLength(text, 'utf8');

describe('sanitizeFileName', () => {
  // These vectors are required of both clients, exactly.
  const SHARED = [
    ['report.txt', 'report.txt'],
    ['10:12 notes.txt', '10_12 notes.txt'],
    ['a<b>c"d|e?f*g.txt', 'a_b_c_d_e_f_g.txt'],
    ['back\\slash.txt', 'back_slash.txt'],
    ['dir/name.txt', 'dir_name.txt'],
    ['tab\there.txt', 'tab_here.txt'],
    ['trailing. . ', 'trailing'],
    ['  spaced.txt  ', 'spaced.txt'],
    ['report‮txt.exe', 'reporttxt.exe'],
    ['CON', '_CON'],
    ['con.txt', '_con.txt'],
    ['LPT1.tar.gz', '_LPT1.tar.gz'],
    ['COM0', '_COM0'],
    ['CONIN$', '_CONIN$'],
    ['console.txt', 'console.txt'],
    ['..', 'file'],
    ['', 'file'],
    ['.hidden', '.hidden'],
    ['é'.repeat(300) + '.txt', 'é'.repeat(125) + '.txt'],
    ['a'.repeat(300), 'a'.repeat(255)],
    ['a'.repeat(300) + '.verylongextension123', 'a'.repeat(255)],
    // Shortening leaves a device name, which is then made safe like any other.
    ['CON' + ' '.repeat(250) + '日本', '_CON'],
    ['aux' + ' '.repeat(246) + '日本.txt', '_aux.txt'],
    // Only ASCII letters are compared without regard to case.
    ['conın$.txt', 'conın$.txt'],
  ];

  test.each(SHARED)('%j -> %j', (input, expected) => {
    expect(sanitizeFileName(input)).toBe(expected);
  });

  test('the long multibyte vector is 254 bytes', () => {
    expect(bytes(sanitizeFileName('é'.repeat(300) + '.txt'))).toBe(254);
  });

  const MORE = [
    // Every forbidden character, and both ends of the control range.
    ['a/b\\c:d*e?f"g<h>i|j', 'a_b_c_d_e_f_g_h_i_j'],
    ['nul\u0000byte', 'nul_byte'],
    ['unit\u001fsep', 'unit_sep'],
    ['del\u007fete', 'del_ete'],
    ['line\nbreak\r.txt', 'line_break_.txt'],
    // Each bidi control is deleted, not replaced.
    [
      'a؜b‎c‏d‪e‫f‬g‭h‮i⁦j⁧k⁨l⁩m',
      'abcdefghijklm',
    ],
    // Trimming repeats until stable and leaves inner and leading dots alone.
    ['. . .', 'file'],
    [' ', 'file'],
    ['...', 'file'],
    [' . name . ', '. name'],
    ['a.b.', 'a.b'],
    ['..a', '..a'],
    ['name .txt', 'name .txt'],
    // A name that only becomes empty or dotted after cleaning.
    ['‮', 'file'],
    ['‮..', 'file'],
    // Reserved device names: any case, any extension, superscript digits.
    ['prn', '_prn'],
    ['Aux.h', '_Aux.h'],
    ['NUL.tar.gz', '_NUL.tar.gz'],
    ['com9.log', '_com9.log'],
    ['LPT0', '_LPT0'],
    ['COM¹', '_COM¹'],
    ['lpt³.txt', '_lpt³.txt'],
    ['conout$.txt', '_conout$.txt'],
    // Names that merely contain a reserved word are untouched.
    ['COM10', 'COM10'],
    ['COM', 'COM'],
    ['LPT', 'LPT'],
    ['nul_', 'nul_'],
    ['my.con', 'my.con'],
    ['.con', '.con'],
    ['CONIN', 'CONIN'],
    // A name that becomes reserved once its forbidden characters are gone.
    ['CON‮', '_CON'],
    ['  NUL  ', '_NUL'],
    // Spaces before the first dot do not hide a device name.
    ['CON .txt', '_CON .txt'],
    ['nul  .tar.gz', '_nul  .tar.gz'],
    ['CON x.txt', 'CON x.txt'],
    // C1 controls are replaced like C0 controls.
    ['a\u0080b\u009fc.txt', 'a_b_c.txt'],
    ['\u0085', '_'],
    ['a\u00a0b.txt', 'a\u00a0b.txt'],
    // Half a surrogate pair is replaced; a whole pair is kept.
    ['a\ud800b.txt', 'a_b.txt'],
    ['a\udc00b.txt', 'a_b.txt'],
    ['\udc00\ud800.txt', '__.txt'],
    ['x\ud83d', 'x_'],
    // Other Unicode is kept.
    ['café 日本語 😀.txt', 'café 日本語 😀.txt'],
    // Not a string at all.
    [null, 'file'],
    [undefined, 'file'],
    [42, 'file'],
  ];

  test.each(MORE)('%j -> %j', (input, expected) => {
    expect(sanitizeFileName(input)).toBe(expected);
  });

  test('length is limited in UTF-8 bytes, cut on a code-point boundary', () => {
    // 4-byte characters: 63 fit beside ".bin" (252 + 4 = 256 would not).
    const emoji = sanitizeFileName('😀'.repeat(100) + '.bin');
    expect(emoji).toBe('😀'.repeat(62) + '.bin');
    expect(bytes(emoji)).toBe(252);
    // 3-byte characters with no extension: 85 fit in 255 bytes.
    expect(sanitizeFileName('日'.repeat(200))).toBe('日'.repeat(85));
    // 255 UTF-16 units of a 3-byte character is far over the byte limit.
    expect(bytes(sanitizeFileName('日'.repeat(255)))).toBeLessThanOrEqual(255);
    // Exactly at the limit is untouched.
    expect(sanitizeFileName('a'.repeat(251) + '.txt')).toBe('a'.repeat(251) + '.txt');
    expect(sanitizeFileName('a'.repeat(252) + '.txt')).toBe('a'.repeat(251) + '.txt');
  });

  test('the extension is kept only when it is short and not the whole name', () => {
    // 16 bytes including the dot is kept.
    const ext16 = '.' + 'x'.repeat(15);
    expect(sanitizeFileName('a'.repeat(300) + ext16)).toBe('a'.repeat(239) + ext16);
    // 17 bytes is not.
    expect(sanitizeFileName('a'.repeat(300) + '.' + 'x'.repeat(16))).toBe('a'.repeat(255));
    // A multibyte extension is measured in bytes.
    const wide = '.' + 'é'.repeat(8); // 17 bytes
    expect(bytes(sanitizeFileName('a'.repeat(300) + wide))).toBe(255);
    expect(sanitizeFileName('a'.repeat(300) + wide).endsWith(wide)).toBe(false);
    // A leading dot is not an extension separator.
    expect(sanitizeFileName('.' + 'a'.repeat(300))).toBe('.' + 'a'.repeat(254));
    // The last dot decides.
    expect(sanitizeFileName('a'.repeat(300) + '.tar.gz')).toBe('a'.repeat(252) + '.gz');
  });

  test('the cut stem is trimmed again', () => {
    // The cut lands just after a run of spaces and a dot.
    const name = 'a'.repeat(248) + ' . ' + 'b'.repeat(50) + '.txt';
    expect(sanitizeFileName(name)).toBe('a'.repeat(248) + '.txt');
    // A stem that trims to nothing falls back to "file".
    expect(sanitizeFileName('.' + ' '.repeat(300) + 'x.txt')).toBe('file.txt');
  });

  test('output is always safe, whatever the input', () => {
    const inputs = [
      ...SHARED.map(([input]) => input),
      ...MORE.map(([input]) => input),
      '/'.repeat(400),
      '‮'.repeat(400),
      ' .'.repeat(400),
      '\ud800',
      'a\udc00b',
      'x'.repeat(100000),
    ];
    for (const input of inputs) {
      const name = sanitizeFileName(input);
      expect(name.length).toBeGreaterThan(0);
      expect(utf8ByteLength(name)).toBeLessThanOrEqual(255);
      // eslint-disable-next-line no-control-regex
      expect(name).not.toMatch(/[/\\:*?"<>|\u0000-\u001f\u007f]/);
      expect(name).not.toMatch(/[؜‎‏‪-‮⁦-⁩]/);
      expect(name).not.toMatch(/^ | $|\.$/);
      expect(name).not.toBe('.');
      expect(name).not.toBe('..');
      // Sanitising a clean name changes nothing.
      expect(sanitizeFileName(name)).toBe(name);
    }
  });

  test('utf8ByteLength agrees with a real encoder', () => {
    for (const text of ['', 'abc', 'é', '日本', '😀', 'aé日😀']) {
      expect(utf8ByteLength(text)).toBe(bytes(text));
    }
    // An unpaired surrogate is encoded as U+FFFD.
    expect(utf8ByteLength('\ud800')).toBe(3);
  });
});

describe('planReceivedFileNames', () => {
  test('sanitises every name and keeps the order', () => {
    expect(planReceivedFileNames(['a:b.txt', 'CON', '../up.txt'])).toEqual([
      'a_b.txt',
      '_CON',
      '.._up.txt',
    ]);
  });

  test('names that collide after sanitising are numbered', () => {
    expect(planReceivedFileNames(['a:b.txt', 'a_b.txt', 'a?b.txt', 'a*b.txt'])).toEqual([
      'a_b.txt',
      'a_b(1).txt',
      'a_b(2).txt',
      'a_b(3).txt',
    ]);
  });

  test('names already in the folder are not reused, in any case', () => {
    expect(
      planReceivedFileNames(
        ['Report.txt', 'notes', '.env'],
        ['report.TXT', 'report(1).txt', 'NOTES', '.env'],
      ),
    ).toEqual(['Report(2).txt', 'notes(1)', '.env(1)']);
  });

  test('a numbered name does not collide with a later file of the batch', () => {
    expect(planReceivedFileNames(['a.txt', 'a.txt', 'a(1).txt'])).toEqual([
      'a.txt',
      'a(1).txt',
      'a(1)(1).txt',
    ]);
  });

  test('a numbered name stays within the byte limit', () => {
    const long = 'é'.repeat(125) + '.txt'; // 254 bytes
    const [first, second] = planReceivedFileNames([long, long]);
    expect(first).toBe(long);
    expect(second).toBe('\u00e9'.repeat(124) + '(1).txt');
    expect(bytes(second)).toBe(255);
  });

  test('a name whose only dot is near the start is numbered within the limit', () => {
    // The text after the dot is too long to be an extension, as on desktop.
    for (const name of ['a.' + 'b'.repeat(253), 'Mr. ' + 'x'.repeat(251)]) {
      const [first, second] = planReceivedFileNames([name, name]);
      expect(first).toBe(name);
      expect(bytes(second)).toBe(255);
      expect(second.endsWith('(1)')).toBe(true);
    }
  });

  test('non-string entries in the folder listing are ignored', () => {
    expect(planReceivedFileNames(['a'], [null, 7, undefined, 'b'])).toEqual(['a']);
  });

  test('refuses more files than one transfer may hold, before planning any', () => {
    const names = Array.from({length: MAX_TRANSFER_FILES + 1}, (_, i) => `f${i}`);
    expect(() => planReceivedFileNames(names)).toThrow(/more than 1000 files/);
    expect(planReceivedFileNames(names.slice(0, MAX_TRANSFER_FILES))).toHaveLength(1000);
    expect(() => planReceivedFileNames('not a list')).toThrow();
  });

  test('a thousand colliding names are planned in linear time', () => {
    const existing = Array.from({length: 20000}, (_, i) => `old${i}.bin`);
    const names = Array.from({length: 1000}, () => 'same.bin');
    const started = Date.now();
    const planned = planReceivedFileNames(names, existing);
    expect(new Set(planned.map(name => name.toLowerCase())).size).toBe(1000);
    // Each candidate is one set lookup; a per-file listing would be far slower.
    expect(Date.now() - started).toBeLessThan(2000);
  });

  test('earlier numbered copies in the folder are skipped once, not per file', () => {
    const existing = ['image.jpg'];
    for (let i = 1; i <= 20000; i++) {
      existing.push(`image(${i}).jpg`);
    }
    const names = Array.from({length: 1000}, () => 'image.jpg');
    const started = Date.now();
    const planned = planReceivedFileNames(names, existing);
    expect(planned[0]).toBe('image(20001).jpg');
    expect(planned[999]).toBe('image(21000).jpg');
    // Counting from 1 again for every file takes several seconds here.
    expect(Date.now() - started).toBeLessThan(2000);
  });
});

describe('assertInboundFileBatch', () => {
  const b64 = Buffer.from('hi').toString('base64');

  test('accepts a file map, parsed or not, and returns it parsed', () => {
    expect(assertInboundFileBatch(JSON.stringify({'a.txt': b64}))).toEqual({'a.txt': b64});
    expect(assertInboundFileBatch({'a.txt': b64})).toEqual({'a.txt': b64});
    expect(assertInboundFileBatch('{}')).toEqual({});
  });

  test('an awkward name no longer rejects the batch', () => {
    expect(() =>
      assertInboundFileBatch(
        JSON.stringify({'../escape.txt': b64, 'CON': b64, '10:12.txt': b64, '': b64}),
      ),
    ).not.toThrow();
  });

  test('refuses anything that is not a map of names to base64 strings', () => {
    for (const content of [
      'null',
      '[]',
      '"text"',
      '42',
      'not json',
      null,
      [],
      JSON.stringify({'a.txt': 1}),
      JSON.stringify({'a.txt': null}),
      JSON.stringify({'a.txt': {length: 5}}),
      JSON.stringify({'a.txt': [b64]}),
    ]) {
      expect(() => assertInboundFileBatch(content)).toThrow(/invalid file list/);
    }
  });

  test('refuses more than 1000 files', () => {
    const batch = count =>
      JSON.stringify(Object.fromEntries(Array.from({length: count}, (_, i) => [`f${i}`, b64])));
    expect(MAX_TRANSFER_FILES).toBe(1000);
    expect(() => assertInboundFileBatch(batch(1000))).not.toThrow();
    expect(() => assertInboundFileBatch(batch(1001))).toThrow(/1001 files exceed the 1000-file limit/);
  });
});

// Received file names come from another device and become file names in the
// download folder. They are made safe rather than refused: one awkward name
// (a colon in a timestamp, a name that is reserved on Windows) must not cost
// the user the whole batch. The rules are shared with the desktop client and
// both must turn the same input into the same name.

// The desktop client applies the same cap (MAX_TRANSFER_FILES).
export const MAX_TRANSFER_FILES = 1000;
export const MAX_FILE_NAME_BYTES = 255;
const MAX_EXTENSION_BYTES = 16;
const FALLBACK_NAME = 'file';

// Path separators, characters Windows forbids in names, and C0 and C1
// controls.
// eslint-disable-next-line no-control-regex
const FORBIDDEN = /[/\\:*?"<>|\u0000-\u001f\u007f-\u009f]/g;
// Bidirectional controls can make "report<RLO>txt.exe" display as an
// innocent name, so they are removed rather than replaced.
const BIDI_CONTROLS = /[؜‎‏‪-‮⁦-⁩]/g;
// Device names Windows reserves whatever the extension. ASCII letters only
// are compared case-insensitively.
const RESERVED =
  /^(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$)$/i;

// Half of a surrogate pair on its own is not a character and has no UTF-8
// form, so a file system would store something else in its place.
function replaceLoneSurrogates(text) {
  let result = '';
  for (const character of text) {
    const codePoint = character.codePointAt(0);
    result += codePoint >= 0xd800 && codePoint <= 0xdfff ? '_' : character;
  }
  return result;
}

const codePointBytes = codePoint =>
  codePoint < 0x80 ? 1 : codePoint < 0x800 ? 2 : codePoint < 0x10000 ? 3 : 4;

/** Length in UTF-8 bytes; an unpaired surrogate counts as U+FFFD (3 bytes). */
export function utf8ByteLength(text) {
  let bytes = 0;
  for (const character of text) {
    bytes += codePointBytes(character.codePointAt(0));
  }
  return bytes;
}

// Longest prefix of whole code points that fits in maxBytes.
function truncateToBytes(text, maxBytes) {
  let bytes = 0;
  let end = 0;
  for (const character of text) {
    bytes += codePointBytes(character.codePointAt(0));
    if (bytes > maxBytes) {
      break;
    }
    end += character.length;
  }
  return text.slice(0, end);
}

// Leading and trailing spaces, then trailing dots, until nothing changes.
// Windows drops trailing dots and spaces silently, so "a.txt." and "a.txt"
// would otherwise name the same file.
function trimName(name) {
  let current = name;
  for (;;) {
    const next = current.replace(/^ +| +$/g, '').replace(/\.+$/, '');
    if (next === current) {
      return current;
    }
    current = next;
  }
}

/**
 * Turn a received name into one that is safe to create in a folder.
 * Never throws and never returns an empty name.
 */
export function sanitizeFileName(name) {
  let safe = typeof name === 'string' ? name : '';
  safe = replaceLoneSurrogates(safe)
    .replace(FORBIDDEN, '_')
    .replace(BIDI_CONTROLS, '');
  safe = trimName(safe);
  if (safe === '') {
    return FALLBACK_NAME;
  }
  if (isReservedName(safe)) {
    safe = '_' + safe;
  }
  if (utf8ByteLength(safe) > MAX_FILE_NAME_BYTES) {
    safe = fitName(...splitExtension(safe));
    // Shortening can leave a reserved name behind: "CON", spaces, then more.
    if (isReservedName(safe)) {
      safe = '_' + safe;
    }
  }
  return safe;
}

// Windows ignores spaces before the first dot when it resolves a device
// name, so "CON .txt" is the console too.
function isReservedName(name) {
  const firstDot = name.indexOf('.');
  const base = firstDot === -1 ? name : name.slice(0, firstDot);
  return RESERVED.test(base.replace(/ +$/, ''));
}

// A short final extension, and the rest. A leading dot, or an extension too
// long to be a real one, is part of the name.
function splitExtension(name) {
  const lastDot = name.lastIndexOf('.');
  if (
    lastDot > 0 &&
    utf8ByteLength(name.slice(lastDot)) <= MAX_EXTENSION_BYTES
  ) {
    return [name.slice(0, lastDot), name.slice(lastDot)];
  }
  return [name, ''];
}

// stem + suffix + extension, with the stem shortened to keep the whole
// within the byte limit.
function fitName(stem, extension, suffix = '') {
  const room =
    MAX_FILE_NAME_BYTES - utf8ByteLength(suffix) - utf8ByteLength(extension);
  let fitted = stem;
  if (utf8ByteLength(stem) > room) {
    fitted = trimName(truncateToBytes(stem, room)) || FALLBACK_NAME;
  }
  return fitted + suffix + extension;
}

// "name(1).ext", shortened if the suffix would push it past the byte limit.
function numberedName(name, number) {
  const [stem, extension] = splitExtension(name);
  return fitName(stem, extension, `(${number})`);
}

/**
 * Check a received file list before anything is done with it.
 *
 * @param {string|object} content the decrypted "files" payload
 * @returns {object} the parsed name -> base64 map
 * @throws {Error} when it is not a file map or holds too many files
 */
export function assertInboundFileBatch(content) {
  let files;
  try {
    files = typeof content === 'string' ? JSON.parse(content) : content;
  } catch {
    files = null;
  }
  if (!files || typeof files !== 'object' || Array.isArray(files)) {
    throw new Error('Inbound files rejected: invalid file list');
  }
  const names = Object.keys(files);
  if (names.length > MAX_TRANSFER_FILES) {
    throw new Error(
      `Inbound files rejected: ${names.length} files exceed the ${MAX_TRANSFER_FILES}-file limit`,
    );
  }
  if (!names.every(name => typeof files[name] === 'string')) {
    throw new Error('Inbound files rejected: invalid file list');
  }
  return files;
}

/**
 * Decide the name every file of a batch is saved under, before the first one
 * is written: each name is made safe, then made unique within the batch and
 * against the files already in the folder. Names are compared without regard
 * to case because Android's shared storage is case-insensitive.
 *
 * @param {string[]} names received names, in order
 * @param {Iterable<string>} existingNames names already in the target folder,
 *   from a single listing
 * @returns {string[]} the name to save each file under, in the same order
 * @throws {Error} when the batch holds too many files
 */
export function planReceivedFileNames(names, existingNames = []) {
  if (!Array.isArray(names) || names.length > MAX_TRANSFER_FILES) {
    throw new Error(
      `Files not saved: more than ${MAX_TRANSFER_FILES} files in one transfer`,
    );
  }
  const used = new Set();
  for (const existing of existingNames) {
    if (typeof existing === 'string') {
      used.add(existing.toLowerCase());
    }
  }
  // The next number to try for each name, so that many files with the same
  // name, or a folder full of earlier numbered copies, cost linear time.
  const nextNumber = new Map();
  return names.map(name => {
    const safe = sanitizeFileName(name);
    let candidate = safe;
    if (used.has(candidate.toLowerCase())) {
      const key = safe.toLowerCase();
      let number = nextNumber.get(key) || 1;
      candidate = numberedName(safe, number);
      while (used.has(candidate.toLowerCase())) {
        number++;
        candidate = numberedName(safe, number);
      }
      nextNumber.set(key, number + 1);
    }
    used.add(candidate.toLowerCase());
    return candidate;
  });
}

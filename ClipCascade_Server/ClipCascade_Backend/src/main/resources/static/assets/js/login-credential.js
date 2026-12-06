/*
 * Sign-in format 2 (docs/LOGIN_FORMAT_2.md): the value the web pages send to
 * the server in place of the password.
 *
 *   stretched  = PBKDF2-HMAC-SHA256(UTF-8(password),
 *                  UTF-8("ClipCascade login 2") || 0x00 || UTF-8(username),
 *                  664937 iterations, 32 bytes)
 *   credential = lowercase hex of PBKDF2-HMAC-SHA256(stretched,
 *                  UTF-8("ClipCascade login credential 2"), 1 iteration, 32 bytes)
 *
 * The username and password are used exactly as typed. Browsers offer Web
 * Crypto only in secure contexts (HTTPS and localhost); on a server reached
 * over plain HTTP, such as a tailnet address, the same derivation runs in
 * plain JavaScript below, which takes about half a second on a laptop and
 * longer on a phone.
 */
(function (root) {
  "use strict";

  const LOGIN_FORMAT = "2";
  const ITERATIONS = 664937;
  const SALT_LABEL = "ClipCascade login 2";
  const CREDENTIAL_LABEL = "ClipCascade login credential 2";
  // Iterations between short pauses of the plain JavaScript loop, so the page
  // can still repaint while it runs.
  const CHUNK = 50000;

  const K = new Int32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
  ]);
  const INITIAL_STATE = new Int32Array([
    0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
  ]);

  // One SHA-256 compression: w[0..15] hold the block, w[16..63] are overwritten.
  function compress(state, w) {
    for (let i = 16; i < 64; i++) {
      const x = w[i - 15];
      const y = w[i - 2];
      const s0 = ((x >>> 7) | (x << 25)) ^ ((x >>> 18) | (x << 14)) ^ (x >>> 3);
      const s1 = ((y >>> 17) | (y << 15)) ^ ((y >>> 19) | (y << 13)) ^ (y >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) | 0;
    }
    let a = state[0];
    let b = state[1];
    let c = state[2];
    let d = state[3];
    let e = state[4];
    let f = state[5];
    let g = state[6];
    let h = state[7];
    for (let i = 0; i < 64; i++) {
      const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
      const t1 = (h + S1 + ((e & f) ^ (~e & g)) + K[i] + w[i]) | 0;
      const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
      const t2 = (S0 + ((a & b) ^ (a & c) ^ (b & c))) | 0;
      h = g;
      g = f;
      f = e;
      e = (d + t1) | 0;
      d = c;
      c = b;
      b = a;
      a = (t1 + t2) | 0;
    }
    state[0] = (state[0] + a) | 0;
    state[1] = (state[1] + b) | 0;
    state[2] = (state[2] + c) | 0;
    state[3] = (state[3] + d) | 0;
    state[4] = (state[4] + e) | 0;
    state[5] = (state[5] + f) | 0;
    state[6] = (state[6] + g) | 0;
    state[7] = (state[7] + h) | 0;
  }

  function wordsToBytes(words) {
    const bytes = new Uint8Array(words.length * 4);
    for (let i = 0; i < words.length; i++) {
      bytes[i * 4] = words[i] >>> 24;
      bytes[i * 4 + 1] = words[i] >>> 16;
      bytes[i * 4 + 2] = words[i] >>> 8;
      bytes[i * 4 + 3] = words[i];
    }
    return bytes;
  }

  // Ends a hash whose state has already taken prefixLength bytes (whole
  // blocks): takes the bytes and the padding, and returns the state.
  function finish(state, bytes, prefixLength) {
    const padded = new Uint8Array(((bytes.length + 9 + 63) >> 6) << 6);
    padded.set(bytes);
    padded[bytes.length] = 0x80;
    const view = new DataView(padded.buffer);
    const bits = (prefixLength + bytes.length) * 8;
    view.setUint32(padded.length - 8, Math.floor(bits / 0x100000000));
    view.setUint32(padded.length - 4, bits >>> 0);
    const w = new Int32Array(64);
    for (let offset = 0; offset < padded.length; offset += 64) {
      for (let i = 0; i < 16; i++) {
        w[i] = view.getInt32(offset + i * 4);
      }
      compress(state, w);
    }
    return state;
  }

  // The states after the key blocks of HMAC-SHA256, computed once per key.
  function hmacStates(key) {
    if (key.length > 64) {
      key = wordsToBytes(finish(INITIAL_STATE.slice(), key, 0));
    }
    const inner = new Uint8Array(64);
    const outer = new Uint8Array(64);
    for (let i = 0; i < 64; i++) {
      const k = i < key.length ? key[i] : 0;
      inner[i] = k ^ 0x36;
      outer[i] = k ^ 0x5c;
    }
    const absorb = (block) => {
      const view = new DataView(block.buffer);
      const state = INITIAL_STATE.slice();
      const w = new Int32Array(64);
      for (let i = 0; i < 16; i++) {
        w[i] = view.getInt32(i * 4);
      }
      compress(state, w);
      return state;
    };
    return { inner: absorb(inner), outer: absorb(outer) };
  }

  function hmac(states, message) {
    const innerDigest = finish(states.inner.slice(), message, 64);
    return finish(states.outer.slice(), wordsToBytes(innerDigest), 64);
  }

  function pause() {
    return new Promise((resolve) => setTimeout(resolve, 0));
  }

  // PBKDF2-HMAC-SHA256 for one 32-byte block, in plain JavaScript.
  async function pbkdf2Sha256Plain(password, salt, iterations) {
    const states = hmacStates(password);
    const first = new Uint8Array(salt.length + 4);
    first.set(salt);
    first[salt.length + 3] = 1;
    const result = hmac(states, first);

    // Later rounds hash a 32-byte value after the 64-byte key block: one
    // block each, whose padding and length (768 bits) never change.
    const w = new Int32Array(64);
    w[8] = 0x80000000 | 0;
    w[15] = 768;
    const inner = new Int32Array(8);
    const outer = new Int32Array(8);
    outer.set(result);
    let done = 1;
    while (done < iterations) {
      const end = Math.min(iterations, done + CHUNK);
      for (; done < end; done++) {
        w.set(outer, 0);
        inner.set(states.inner);
        compress(inner, w);
        w.set(inner, 0);
        outer.set(states.outer);
        compress(outer, w);
        for (let i = 0; i < 8; i++) {
          result[i] ^= outer[i];
        }
      }
      if (done < iterations) {
        await pause();
      }
    }
    return wordsToBytes(result);
  }

  async function pbkdf2Sha256(password, salt, iterations) {
    const subtle = root.crypto && root.crypto.subtle;
    if (subtle && root.isSecureContext !== false) {
      try {
        const key = await subtle.importKey("raw", password, "PBKDF2", false, ["deriveBits"]);
        const bits = await subtle.deriveBits(
          { name: "PBKDF2", hash: "SHA-256", salt, iterations },
          key,
          256
        );
        return new Uint8Array(bits);
      } catch (error) {
        // Some browsers refuse an empty key here; the plain path takes any.
      }
    }
    return pbkdf2Sha256Plain(password, salt, iterations);
  }

  function toHex(bytes) {
    let hex = "";
    for (let i = 0; i < bytes.length; i++) {
      hex += (bytes[i] < 16 ? "0" : "") + bytes[i].toString(16);
    }
    return hex;
  }

  /** The format 2 credential of an account, as a 64-character hex string. */
  async function deriveLoginCredential(username, password) {
    const encoder = new TextEncoder();
    const label = encoder.encode(SALT_LABEL);
    const name = encoder.encode(username);
    const salt = new Uint8Array(label.length + 1 + name.length);
    salt.set(label);
    salt.set(name, label.length + 1);
    const stretched = await pbkdf2Sha256(encoder.encode(password), salt, ITERATIONS);
    return toHex(await pbkdf2Sha256(stretched, encoder.encode(CREDENTIAL_LABEL), 1));
  }

  /**
   * The format 1 value (SHA3-512 of the password), sent once and only when
   * the server asks for it to move an account to format 2. Needs js-sha3.
   */
  function legacyLoginCredential(password) {
    return root.sha3_512(password);
  }

  root.ClipCascadeLogin = Object.freeze({
    LOGIN_FORMAT,
    ITERATIONS,
    deriveLoginCredential,
    legacyLoginCredential,
  });
})(typeof window !== "undefined" ? window : globalThis);

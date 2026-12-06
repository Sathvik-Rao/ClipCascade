// Sign-in format 2 (docs/LOGIN_FORMAT_2.md): what the app sends to the server
// in place of the password.
//
//   stretched  = PBKDF2-HMAC-SHA256(UTF-8(password),
//                  UTF-8("ClipCascade login 2") || 0x00 || UTF-8(username),
//                  664937 iterations, 32 bytes)
//   credential = lowercase hex of PBKDF2-HMAC-SHA256(stretched,
//                  UTF-8("ClipCascade login credential 2"), 1 iteration, 32 bytes)
//
// The username and password are used exactly as typed. The clipboard
// encryption key is derived separately and is not changed by this format.

import {pbkdf2} from '@react-native-module/pbkdf2';
import {Buffer} from 'buffer';
import {sha3_512} from 'js-sha3';

export const LOGIN_FORMAT = '2';
export const LOGIN_ITERATIONS = 664937;

const SALT_LABEL = 'ClipCascade login 2';
const CREDENTIAL_LABEL = 'ClipCascade login credential 2';

const pbkdf2Sha256 = (password, salt, iterations) =>
  new Promise((resolve, reject) => {
    pbkdf2(password, salt, iterations, 32, 'sha256', (error, key) => {
      if (error) {
        reject(error);
      } else {
        resolve(Buffer.from(key));
      }
    });
  });

/** The format 2 credential of an account: 64 lowercase hex characters. */
export async function deriveLoginCredential(username, password) {
  const salt = Buffer.concat([
    Buffer.from(SALT_LABEL, 'utf8'),
    Buffer.from([0]),
    Buffer.from(username, 'utf8'),
  ]);
  const stretched = await pbkdf2Sha256(
    Buffer.from(password, 'utf8'),
    salt,
    LOGIN_ITERATIONS,
  );
  const credential = await pbkdf2Sha256(
    stretched,
    Buffer.from(CREDENTIAL_LABEL, 'utf8'),
    1,
  );
  return credential.toString('hex');
}

/**
 * The format 1 value: SHA3-512 of the password. It is sent once, during a
 * sign-in with the typed password, and only when the server asks for it to
 * move the account to format 2.
 */
export function legacyLoginCredential(password) {
  return sha3_512(password).toLowerCase();
}

/** Whether a saved value is a format 2 credential (a format 1 digest is not). */
export function isLoginCredential(value) {
  return typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
}

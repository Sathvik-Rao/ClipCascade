// The web pages' sign-in credential (src/main/resources/static/assets/js/
// login-credential.js) against the vectors of docs/LOGIN_FORMAT_2.md, on both
// of its paths: Web Crypto, and the plain JavaScript that pages served over
// plain HTTP use. Run with: node --test src/test/js/login-credential.test.mjs
import assert from "node:assert/strict";
import { pbkdf2Sync } from "node:crypto";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const js = new URL("../../main/resources/static/assets/js/", import.meta.url);
const CREDENTIAL_SCRIPT = readFileSync(new URL("login-credential.js", js), "utf8");
const SHA3_SCRIPT = readFileSync(new URL("sha3.min.js", js), "utf8");

const VECTORS = [
  ["admin", "test-admin-password", "ee03421f32d9912e373e907640bdc134eb00729de186c604d8b53686c209bb49"],
  ["alice", "correct horse battery staple", "c89198794905b60722d64a9b3182cc473dcde69be2fa7a4583ec76f0158803ef"],
  [
    "Ünïcødé",
    "пароль \u{1f511} Ünïcødé",
    "7c564f36879181cc603cf288a1e8b929c91180d6e90ce2b71b7c383c180adc4f",
  ],
  ["admin", "admin123", "e4c7571b273fb9b4b27fa6c73f41e0055d9b042dfe412796ca8ee8a06b418b06"],
];

// A page's globals: js-sha3 and the script attach to window.
function page({ webCrypto, secure }) {
  const context = { TextEncoder, setTimeout, Uint8Array, Int32Array, DataView, Promise, Math, Object };
  context.window = context;
  if (webCrypto) {
    context.crypto = globalThis.crypto;
  }
  context.isSecureContext = secure;
  vm.createContext(context);
  vm.runInContext(SHA3_SCRIPT, context);
  vm.runInContext(CREDENTIAL_SCRIPT, context);
  return context.ClipCascadeLogin;
}

const PATHS = {
  "Web Crypto": { webCrypto: true, secure: true },
  "plain JavaScript (no Web Crypto)": { webCrypto: false, secure: false },
  "plain JavaScript (insecure context)": { webCrypto: true, secure: false },
};

for (const [name, options] of Object.entries(PATHS)) {
  test(`${name}: the published vectors`, async () => {
    const login = page(options);
    for (const [username, password, expected] of VECTORS) {
      assert.equal(await login.deriveLoginCredential(username, password), expected, username);
    }
  });

  test(`${name}: an empty password, as Node's own PBKDF2 computes it`, async () => {
    const salt = Buffer.concat([Buffer.from("ClipCascade login 2"), Buffer.from([0]), Buffer.from("bob")]);
    const stretched = pbkdf2Sync(Buffer.alloc(0), salt, 664937, 32, "sha256");
    const expected = pbkdf2Sync(stretched, Buffer.from("ClipCascade login credential 2"), 1, 32, "sha256");
    assert.equal(await page(options).deriveLoginCredential("bob", ""), expected.toString("hex"));
  });
}

test("the format 1 value is SHA3-512 of the password", () => {
  const login = page(PATHS["Web Crypto"]);
  assert.equal(
    login.legacyLoginCredential("admin123"),
    "5ec73815fe122068a506d57c351bdae988495237ba77b483e2ae01c3df3e7899" +
      "9e9870990b7d99a86906b6cbe2080b1ca5487646bdc70bba185e069f87260dea"
  );
  assert.equal(login.LOGIN_FORMAT, "2");
});

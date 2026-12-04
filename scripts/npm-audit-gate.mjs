#!/usr/bin/env node
// Fails on any high or critical npm advisory except the ones listed below.
//
// Every exception must name the advisory, say why it cannot reach users, and
// carry a review date. An expired exception fails the gate, so it cannot be
// forgotten.
//
// Usage (from ClipCascade_Mobile/src):
//   npm audit --omit=dev --json > audit.json || true
//   node ../../scripts/npm-audit-gate.mjs audit.json

import { readFileSync } from "node:fs";

const EXCEPTIONS = [
  {
    ids: ["GHSA-5p2g-fcmc-qvqq", "GHSA-w3rx-r6r6-pgpr"],
    package: "image-size",
    reason:
      "Pulled in only by metro (react-native's JavaScript bundler) to read the size of the " +
      "app's own image assets at build time. It is not part of the shipped app and never " +
      "parses untrusted files. The fixed image-size 2.x has an incompatible API that the " +
      "metro version react-native 0.80 pins cannot load; newer metro dropped the dependency.",
    reviewBy: "2027-03-01",
  },
];

const SEVERE = new Set(["high", "critical"]);

function advisoryId(url) {
  const match = /GHSA-[0-9a-z]{4}-[0-9a-z]{4}-[0-9a-z]{4}/i.exec(url || "");
  return match ? match[0] : null;
}

const report = JSON.parse(readFileSync(process.argv[2], "utf8"));
if (!report.vulnerabilities) {
  console.error("Unexpected npm audit output (no 'vulnerabilities' key).");
  process.exit(1);
}

const today = new Date().toISOString().slice(0, 10);
const failures = [];
const allowed = [];

for (const exception of EXCEPTIONS) {
  if (exception.reviewBy < today) {
    failures.push(`exception for ${exception.package} expired on ${exception.reviewBy}; review it`);
  }
}

for (const [name, vulnerability] of Object.entries(report.vulnerabilities)) {
  for (const via of vulnerability.via || []) {
    // String entries point at another vulnerable package, which is reported on its own.
    if (typeof via !== "object" || !SEVERE.has(via.severity)) continue;
    const id = advisoryId(via.url);
    const exception = EXCEPTIONS.find((e) => e.package === name && id && e.ids.includes(id));
    const line = `${name} ${via.severity} ${id || via.url || via.title}`;
    if (exception) allowed.push(line);
    else failures.push(line);
  }
}

for (const line of allowed) console.log(`allowed (documented exception): ${line}`);
if (failures.length) {
  console.error("npm audit gate failed:");
  for (const line of failures) console.error(`  - ${line}`);
  process.exit(1);
}
console.log("npm audit gate passed: no unexcepted high or critical advisories.");

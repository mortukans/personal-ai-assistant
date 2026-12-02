// Minimal App Store Connect API client (ES256 JWT). No secrets are hardcoded.
// Credentials come from the environment:
//   ASC_KEY_ID, ASC_ISSUER_ID, and either ASC_KEY_P8 (the .p8 CONTENTS) or ASC_KEY_PATH (a file).
// Usage: import { asc, appIdForBundle } from './client.mjs'
import { readFileSync } from 'node:fs';
import { createSign } from 'node:crypto';

const KEY_ID = process.env.ASC_KEY_ID;
const ISSUER = process.env.ASC_ISSUER_ID;

function privateKey() {
  const raw = process.env.ASC_KEY_P8
    ?? (process.env.ASC_KEY_PATH ? readFileSync(process.env.ASC_KEY_PATH, 'utf8') : null);
  if (!raw) throw new Error('Set ASC_KEY_P8 (contents) or ASC_KEY_PATH (file) for the ASC API key.');
  // Accept raw PEM or base64-of-the-.p8 (matches the Fastfile's tolerance).
  return raw.includes('PRIVATE KEY') ? raw : Buffer.from(raw, 'base64').toString('utf8');
}

function jwt() {
  if (!KEY_ID || !ISSUER) throw new Error('Set ASC_KEY_ID and ASC_ISSUER_ID.');
  const key = privateKey();
  const b64 = (o) => Buffer.from(JSON.stringify(o)).toString('base64url');
  const now = Math.floor(Date.now() / 1000);
  const h = b64({ alg: 'ES256', kid: KEY_ID, typ: 'JWT' });
  const p = b64({ iss: ISSUER, iat: now, exp: now + 1200, aud: 'appstoreconnect-v1' });
  const sig = createSign('sha256').update(`${h}.${p}`).sign({ key, dsaEncoding: 'ieee-p1363' }).toString('base64url');
  return `${h}.${p}.${sig}`;
}

export async function asc(method, path, body) {
  const res = await fetch(`https://api.appstoreconnect.apple.com/v1${path}`, {
    method,
    headers: { Authorization: `Bearer ${jwt()}`, 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  const json = text ? JSON.parse(text) : null;
  if (!res.ok) throw new Error(`${method} ${path} → ${res.status}: ${JSON.stringify(json?.errors ?? json).slice(0, 600)}`);
  return json;
}

/** Resolve the numeric app record id from a bundle id (no need to hardcode it). */
export async function appIdForBundle(bundleId) {
  const r = await asc('GET', `/apps?filter[bundleId]=${encodeURIComponent(bundleId)}&limit=1`);
  return r.data[0]?.id ?? null;
}

#!/usr/bin/env node
/**
 * Poll TestFlight build processing state for a bundle id.
 *   node tools/asc/tf.mjs [bundleId]     (default lv.assistant)
 * Reads ASC_KEY_ID / ASC_ISSUER_ID / ASC_KEY_P8 (or ASC_KEY_PATH) from the environment.
 * After a fastlane upload, Apple processes the build for ~10-20 min before it is VALID in TestFlight.
 */
import { asc, appIdForBundle } from './client.mjs';

const bundleId = process.argv[2] ?? 'lv.assistant';
const appId = await appIdForBundle(bundleId);
if (!appId) {
  console.error(`No App Store Connect app record for bundle id ${bundleId}. Create it in My Apps → +.`);
  process.exit(2);
}

const r = await asc('GET', `/builds?filter[app]=${appId}&sort=-version&limit=5`);
if (!r.data.length) {
  console.log(`App ${bundleId} (${appId}): no builds yet (none uploaded, or still processing before it appears).`);
  process.exit(0);
}
console.log(`Recent builds for ${bundleId} (${appId}):`);
for (const b of r.data) {
  const a = b.attributes;
  console.log(`  build ${a.version}  ${a.processingState}  uploaded ${a.uploadedDate ?? '?'}  expired=${a.expired}`);
}
const valid = r.data.find((b) => b.attributes.processingState === 'VALID');
console.log(valid ? `\nVALID build available in TestFlight: ${valid.attributes.version}` : `\nNewest build still PROCESSING — re-run in a few minutes.`);

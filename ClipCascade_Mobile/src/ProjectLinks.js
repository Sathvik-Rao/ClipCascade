import {allowedDonateUrl} from './networkPolicy';

export const GITHUB_URL = 'https://github.com/Sathvik-Rao/ClipCascade';
export const HELP_URL = `${GITHUB_URL}/blob/main/README.md`;
// The donation link is read from the project's metadata.
export const METADATA_URL =
  'https://raw.githubusercontent.com/Sathvik-Rao/ClipCascade/main/metadata.json';

const METADATA_TIMEOUT_MS = 5000;

/**
 * Look up the donation link and open it.
 *
 * Called only when the user taps Donate. Nothing is requested at startup or
 * in the background, so the metadata host never learns that the app is
 * running. The link is opened only if it passes the donation allow-list.
 *
 * @throws {Error} when the link cannot be fetched, is not allowed, or cannot
 *   be opened
 */
export async function openDonateLink({fetchRequest = fetch, openUrl}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), METADATA_TIMEOUT_MS);
  let metadata;
  try {
    const response = await fetchRequest(METADATA_URL, {signal: controller.signal});
    if (!response.ok) {
      throw new Error(`Project metadata request failed (${response.status})`);
    }
    metadata = await response.json();
  } finally {
    clearTimeout(timer);
  }
  const url = allowedDonateUrl(metadata?.funding);
  if (!url) {
    throw new Error('No usable donation link was found');
  }
  await openUrl(url);
  return url;
}

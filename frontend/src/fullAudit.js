// Input helpers shared by the Social tab and the Full Audit page. Pure, no React.

// "name", "@name" or an instagram.com profile link -> "name", else null.
// Same rules as outreach/leads.py:normalise_handle (test_outreach_leads.py runs
// both on the same cases): links only on instagram.com (www. or m.), /_u/<name>
// allowed, non profile paths refused, no trailing "." or "..", and anything
// that looks like a web address (glowco.com) is not a username.
const IG_NOT_PROFILES = new Set([
  'p', 'reel', 'reels', 'tv', 'explore', 'stories', 'accounts', 'direct',
  'about', 'developer', 'legal',
]);
const IG_TLDS = new Set([
  'com', 'net', 'org', 'in', 'io', 'co', 'ae', 'uk', 'sg', 'am', 'me', 'app', 'shop',
  'store', 'online', 'site', 'biz', 'info', 'xyz', 'us', 'au', 'ca', 'de', 'fr', 'gg', 'ly',
]);

function looksLikeHost(text) {
  const labels = text.toLowerCase().split('.');
  return labels.length >= 2 && labels.every(l => l) && IG_TLDS.has(labels[labels.length - 1]);
}

export function parseInstagramUsername(text) {
  let raw = String(text || '').trim();
  const hadScheme = /^https?:\/\//i.test(raw);
  raw = raw.replace(/^https?:\/\//i, '').split(/[?#]/)[0];
  const parts = raw.split('/');
  let name;
  if (looksLikeHost(parts[0])) {
    const host = parts[0].toLowerCase().replace(/^(www\.|m\.)/, '');
    if (host !== 'instagram.com') return null;
    let segments = parts.slice(1).filter(Boolean);
    if (segments.length && segments[0].toLowerCase() === '_u') segments = segments.slice(1);
    if (!segments.length) return null;
    name = segments[0];
  } else if (hadScheme) {
    return null;
  } else {
    name = parts[0].replace(/^@/, '');
  }
  if (!/^[A-Za-z0-9._]{1,30}$/.test(name) || name.endsWith('.') || name.includes('..')
      || looksLikeHost(name) || IG_NOT_PROFILES.has(name.toLowerCase())) {
    return null;
  }
  return name;
}

const IPV4 = /^\d{1,3}(\.\d{1,3}){3}$/;

// A website link typed by hand -> { url, host } with https:// added when no
// scheme was given, or null when it does not look like a public site. Only a
// first filter for typos: the server still runs validate_public_url.
export function normaliseWebsite(text) {
  let url = String(text || '').trim();
  if (!url) return null;
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(url)) url = `https://${url}`;
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return null;
  }
  if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return null;
  if (parsed.username || parsed.password) return null;
  const host = parsed.hostname.toLowerCase().replace(/\.$/, '');
  if (!host || IPV4.test(host) || host.includes(':') || host.startsWith('[')) return null;
  const labels = host.split('.');
  if (labels.length < 2 || labels.some(l => !l)) return null;
  if (!/^[a-z]{2,}$|^xn--[a-z0-9-]+$/.test(labels[labels.length - 1])) return null;
  if (['localhost', 'local', 'internal', 'lan', 'home', 'test', 'invalid', 'example'].includes(labels[labels.length - 1])) return null;
  return { url, host: host.replace(/^www\./, '') };
}

// Company name for the Full Audit page: what was typed, else the Instagram
// display name once known, else the website host, else the username.
export function defaultCompany({ typed, displayName, host, username }) {
  return (typed || '').trim() || (displayName || '').trim() || host || username || '';
}

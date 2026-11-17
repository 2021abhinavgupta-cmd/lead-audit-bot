// Input helpers shared by the Social tab and the Full Audit page. Pure, no React.

// "name", "@name" or an instagram.com profile link -> "name", else null.
// Same rules as outreach/leads.py:normalise_handle (test_outreach_leads.py runs
// both on the same cases). A link (scheme, "www.", a bare Instagram host, or a
// dotted host followed by "/") must be on instagram.com, www. or m.; /_u/<name>
// is allowed and non profile paths are refused. A bare dotted token such as
// "glow.co" or "brand.in" is a username. No leading or trailing ".", no "..".
// A bare token with a further path segment ("foo/bar") is ambiguous and gives
// null. Only ASCII whitespace, U+00A0 and U+FEFF are trimmed from the ends; any
// other control character anywhere gives null.
const IG_NOT_PROFILES = new Set([
  'p', 'reel', 'reels', 'tv', 'explore', 'stories', 'accounts', 'direct',
  'about', 'developer', 'legal', 'share', 's', 'login', 'web', 'challenge',
  'emails', 'oauth', 'nametag', 'directory', 'privacy', 'press', 'download',
  'topics', 'popular', 'locations', 'tags', 'invites', '_u',
]);
const IG_EDGE_SPACE = /^[ \t\r\n\f\v\u00a0\ufeff]+|[ \t\r\n\f\v\u00a0\ufeff]+$/g;
// eslint-disable-next-line no-control-regex
const IG_CONTROL = /[\u0000-\u001f\u007f-\u009f]/;
const IG_HOSTS = new Set(['instagram.com', 'www.instagram.com', 'm.instagram.com']);

export function parseInstagramUsername(text) {
  let raw = String(text || '').replace(IG_EDGE_SPACE, '');
  if (IG_CONTROL.test(raw)) return null;
  const hadScheme = /^https?:\/\//i.test(raw);
  raw = raw.replace(/^https?:\/\//i, '').split(/[?#]/)[0];
  const parts = raw.split('/');
  const first = parts[0].toLowerCase();
  const isLink = hadScheme || first.startsWith('www.') || IG_HOSTS.has(first)
    || (parts.length > 1 && first.includes('.'));
  let name;
  if (isLink) {
    if (!IG_HOSTS.has(first)) return null;
    let segments = parts.slice(1).filter(Boolean);
    if (segments.length && segments[0].toLowerCase() === '_u') segments = segments.slice(1);
    if (!segments.length) return null;
    name = segments[0];
  } else {
    if (parts.slice(1).some(Boolean)) return null;
    name = parts[0].replace(/^@/, '');
  }
  if (!/^[A-Za-z0-9._]{1,30}$/.test(name) || name.startsWith('.') || name.endsWith('.')
      || name.includes('..') || IG_NOT_PROFILES.has(name.toLowerCase())) {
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

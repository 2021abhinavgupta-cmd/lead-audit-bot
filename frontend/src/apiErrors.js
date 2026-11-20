// Shared reading of API errors. A route's `detail` is a string, an object
// ({message, code, problems?, warnings?}) or, for a FastAPI validation error,
// a list of {msg}. Never render an object as "[object Object]".

export function errDetail(err) {
  return err?.response?.data?.detail;
}

// The 409 every AI route answers while AI_CALLS_ENABLED is off (owner decision D8).
export const AI_OFF_TEXT = 'AI is off (AI_CALLS_ENABLED=false), so this step was not run. '
  + 'Do it by hand (the Outreach tab needs no AI), or turn AI on in the server settings.';

// Readable text for any API error.
export function errText(err) {
  const d = errDetail(err);
  if (d == null || d === '') return err?.message || 'Request failed.';
  if (typeof d === 'string') return d;
  if (!Array.isArray(d) && d.code === 'ai_disabled') return AI_OFF_TEXT;
  if (Array.isArray(d)) {
    const msgs = d.map((item) => (item && typeof item === 'object' ? item.msg : String(item))).filter(Boolean);
    return msgs.length ? msgs.join('; ') : 'Request failed.';
  }
  const problems = Array.isArray(d.problems) && d.problems.length ? ` ${d.problems.join(' ')}` : '';
  return `${d.message || d.code || 'Request failed.'}${problems}`;
}

// The machine readable code of an object detail ('' when there is none).
export function errCode(err) {
  const d = errDetail(err);
  return d && typeof d === 'object' && !Array.isArray(d) ? d.code || '' : '';
}

// The /api/send 409 for unacknowledged review warnings or a stale draft: the
// only refusal that "send anyway" (acknowledge_warnings) can get past.
export function isReviewWarning(err) {
  const d = errDetail(err);
  return err?.response?.status === 409 && !!d && typeof d === 'object' && !Array.isArray(d)
    && !d.code && Array.isArray(d.warnings);
}

// Refusals that every later send in a run would hit too: stop the loop at
// once instead of failing (and pausing between) each remaining item.
const RUN_STOPPING_CODES = new Set([
  'sending_paused', 'legacy_cold_disabled', 'main_domain_sender',
  'outreach_sender_missing', 'outreach_not_ready', 'weekly_cap', 'daily_cap',
  // every later AI draft in a run is refused the same way
  'ai_disabled',
]);

export function stopsTheRun(err) {
  return err?.response?.status === 423 || RUN_STOPPING_CODES.has(errCode(err));
}

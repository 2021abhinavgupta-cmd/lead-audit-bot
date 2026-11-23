// "What happens next" for one outreach lead, in plain words.
//
// One pure function (no React, no network) turns a lead's status, its
// blockers, whether it has an audit and the sending state into: a short
// title, one sentence, one primary action and the plain reasons behind it.
// The lead panel banner and the status strip on every lead row both use it,
// so the two never disagree. Tested by test_outreach_next.py (runs this file
// in node when node is installed, and reads the source otherwise).

// Shown in India time, where the owner and the send windows are. A naive
// "YYYY-MM-DD HH:MM:SS" value from the API is UTC.
export function whenText(value) {
  if (!value) return '';
  let text = String(value).trim();
  if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(text)) text = `${text.replace(' ', 'T')}Z`;
  const when = new Date(text);
  if (Number.isNaN(when.getTime())) return String(value);
  return when.toLocaleString('en-IN', {
    timeZone: 'Asia/Kolkata', weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
  });
}

// The server's queue blockers (outreach/service.py _check) in plain words.
// Anything not listed here is shown as the server wrote it.
const REASONS = [
  [/^No manual audit yet/i, 'Nobody has audited this lead yet.'],
  [/^No Instagram handle/i, 'There is no Instagram handle: find their Instagram and add it under Edit details.'],
  [/^No email address/i, 'There is no email address: add one under Edit details.'],
  [/^The email address is not valid/i, 'The email address does not look right: fix it under Edit details.'],
  [/^The email address is on the suppression list/i, 'This person asked not to be emailed (or bounced before), so they never get cold email.'],
  [/^Already emailed/i, 'This address has been emailed before, and nobody gets cold email twice.'],
  [/^Another active lead has this email or handle/i, 'Another lead in the list has the same email or Instagram (a duplicate).'],
  [/^The industry is not on the approved list/i, 'The industry is not one we email: pick an approved industry under Edit details, or archive the lead.'],
  [/^The geography is Other/i, 'The country is set to Other, which has no approved email. Choose India, UAE or UK/Singapore under Edit details.'],
  [/^Too big for cold email|^Revenue over 50 Cr/i, 'Too big for cold email: contact on LinkedIn instead.'],
  [/^Email goes to a generic inbox/i, 'The email goes to a shared inbox (like info@ or help@). Find the founder or marketing head by name and put their own email under Edit details.'],
  [/^No named contact/i, 'No person is named to email. Add the founder or marketing head under Edit details (or use the contact the audit found).'],
  [/^The score is (\d+); at least (\d+)/i, (m) => `The lead scores ${m[1]} of 5 and needs at least ${m[2]} (see the score under 1, The lead).`],
  [/^The outreach mailbox is not set up/i, 'The outreach email address is not set up yet (a one time setup step, see the bar at the top).'],
  [/^The manual audit has no brand observation/i, 'The audit has no observation yet (the one specific thing the first email mentions).'],
  [/^Finding (\d+) needs why and fix/i, (m) => `Finding ${m[1]} needs "why it matters" and "fix" written for the PDF.`],
  [/^The manual audit has (\d+) findings/i, (m) => `The audit has ${m[1]} findings; the follow-up needs at least 3.`],
  [/days old|no readable date/i,'The audit is too old: look at the profile again and save a fresh audit.'],
  [/^Missing variables/i, 'Something the first email needs is missing from the audit (usually the observation or the chosen number).'],
  [/^Day 1 copy:/i, (m, b) => `The first email breaks a writing rule: ${b.replace(/^Day 1 copy:\s*/i, '')}`],
  [/^Day 4 copy:/i, (m, b) => `The follow-up breaks a writing rule: ${b.replace(/^Day 4 copy:\s*/i, '')}`],
  [/^The lead is archived/i, 'The lead is archived.'],
];

export function plainReason(blocker) {
  const text = String(blocker || '').trim();
  for (const [re, out] of REASONS) {
    const m = text.match(re);
    if (m) return typeof out === 'function' ? out(m, text) : out;
  }
  return text;
}

// Reasons that are app setup, not something wrong with this lead.
const SETUP_RE = /^The outreach mailbox is not set up/i;
// Reasons that are just "no audit yet" (handled as the audit step itself).
const NO_AUDIT_RE = /^No manual audit yet/i;
// Reasons that only a status change explains (shown by the status itself).
const STATUS_RE = /^The lead is '/i;

// The plain reasons a lead cannot get its emails made, split into what is
// wrong with the lead and what is app setup.
export function splitReasons(blockers) {
  const lead = [];
  const setup = [];
  for (const b of blockers || []) {
    if (NO_AUDIT_RE.test(b) || STATUS_RE.test(b)) continue;
    (SETUP_RE.test(b) ? setup : lead).push(plainReason(b));
  }
  return { lead, setup };
}

// Why nothing can be sent right now, from GET /api/sending/status (or '').
export function sendingHold(sending) {
  if (!sending) return '';
  if (sending.prep_lock?.on) {
    return `the weekly prep job is running, so sending is locked until ${sending.prep_lock.until_hhmm_ist || 'it ends'} India time`;
  }
  if (sending.paused) return 'sending is paused for now (see the bar at the top)';
  return '';
}

const DONE = 'done';

/**
 * The next step for one lead.
 *
 * @param {object} lead         the outreach lead (GET /api/outreach/leads/{id} or a list row)
 * @param {object} [opts]
 * @param {string[]|null} [opts.blockers]  the queue blockers; null on a list row (not loaded)
 * @param {boolean} [opts.hasAudit]        a manual audit is saved (default lead.has_manual_audit)
 * @param {object|null} [opts.sending]     GET /api/sending/status
 * @param {object|null} [opts.geographyLabel]  the lead's country name for the sentence
 * @param {boolean} [opts.liveRunning]     Claude is auditing this lead live right now
 * @returns {{key: string, tone: string, title: string, text: string,
 *            action: {id: string, label: string}|null, reasons: string[], setup: string[]}}
 *   tone: 'todo' (your move), 'ready' (good to go), 'wait' (nothing to do
 *   yet), 'warn' (check something), 'stop' (it ended or cannot go), 'done'.
 *   action.id: 'audit', 'queue', 'read', 'send', 'fix', 'resolve', 'retry',
 *   'unarchive', 'reply'.
 */
export function nextStep(lead, opts = {}) {
  const l = lead || {};
  const blockers = opts.blockers ?? null;
  const hasAudit = opts.hasAudit ?? !!l.has_manual_audit;
  const hold = sendingHold(opts.sending);
  const country = opts.geographyLabel || '';
  const { lead: reasons, setup } = splitReasons(blockers || []);
  const out = (key, tone, title, text, action = null, extra = {}) => ({
    key, tone, title, text, action, reasons: extra.reasons || [], setup: extra.setup || [],
  });

  if (opts.liveRunning) {
    return out('auditing', 'wait', 'Claude is auditing this lead now',
      'Watch the browser window: it opens the website and the public Instagram, then saves the audit here. Sending is locked until it finishes.');
  }

  if (l.archived_at) {
    return out('archived', 'stop', 'Archived',
      'This lead is kept but put aside (off target). It is never emailed while archived.',
      { id: 'unarchive', label: 'Unarchive' });
  }

  // Over 50 Cr is LinkedIn only (brief section 03): never a cold email, said before anything else.
  if (l.revenue_band === 'over_50cr' && [undefined, null, '', 'needs_research', 'ready', 'queued'].includes(l.status)) {
    return out('too_big', 'stop', 'Too big for cold email: contact on LinkedIn instead',
      'This company is over 50 Cr, and we never cold email those. Find the right person on LinkedIn and write to them there, '
      + 'or archive the lead. If the size is wrong, change it under Edit details.');
  }

  switch (l.status) {
    case 'check_delivery': {
      const which = l.touch2_due_at ? 'the follow-up' : 'the first email';
      return out('check_delivery', 'warn', 'Check if the email went out',
        `It is not certain ${which} was sent. Look in the outreach mailbox Sent folder, then record what you found below.`,
        { id: 'resolve', label: 'Record what I found' });
    }
    case 'failed': {
      const onRecord = !!(l.touch1_history_id || l.touch1_message_id);
      if (onRecord) {
        return out('failed_final', 'stop', 'Sending failed, and it will not be retried',
          `${l.last_error ? `${l.last_error} ` : ''}The first email is on record, so this person is never emailed again.`);
      }
      return out('failed', 'warn', 'Sending failed',
        `${l.last_error ? `${l.last_error} ` : ''}Fix the cause, then make the emails again.`,
        { id: 'retry', label: 'Try again' });
    }
    case 'replied_manual':
      return out('replied', DONE, 'Replied: answer by hand',
        'They wrote back. Answer them yourself from the outreach mailbox (see Replies). Nothing more is sent automatically.',
        { id: 'reply', label: 'Open Replies' });
    case 'bounced':
      return out('bounced', 'stop', 'The email bounced',
        'The address does not work. Nothing more goes to this person.');
    case 'unsubscribed':
      return out('unsubscribed', 'stop', 'Asked not to be emailed',
        'They opted out. Nothing more goes to this person, ever.');
    case 'inactive':
      return out('inactive', 'stop', 'Finished: no reply',
        l.inactive_reason || 'Both emails went (or the follow-up window passed) and they did not reply. Nothing more is sent.');
    case 'sending_1':
      return out('sending_1', 'wait', 'Sending the first email now',
        'It is in the send group that is running. Nothing to do.');
    case 'sending_2':
      return out('sending_2', 'wait', 'Sending the follow-up now', 'Nothing to do.');
    case 'sent_1': {
      const due = whenText(l.touch2_due_at);
      return out('waiting_followup', 'wait',
        due ? `Waiting for the follow-up on ${due}` : 'First email sent: waiting for the follow-up',
        `The first email went${l.touch1_sent_at ? ` on ${whenText(l.touch1_sent_at)}` : ''}. The follow-up with the PDF goes `
        + 'automatically 4 days later, only if they have not replied. A reply stops it.');
    }
    case 'queued':
      if (blockers && reasons.length) {
        return out('queued_blocked', 'warn', 'Emails made, but something changed',
          'This lead cannot go out as it is. Fix the reasons below; the emails are made again after a change.',
          { id: 'fix', label: 'Edit details' }, { reasons, setup });
      }
      if (hold) {
        return out('queued_hold', 'ready', 'Emails ready: read them',
          `Read both emails and the PDF below. They cannot go out yet because ${hold}.`,
          { id: 'read', label: 'Read the emails' }, { setup });
      }
      return out('queued', 'ready', 'Emails ready: read them, then send',
        `Read both emails and the PDF below. To send, use "Send a group" at the top of the page: choose ${country || 'its country'}, tick this lead and press Send.`,
        { id: 'send', label: 'How to send it' }, { setup });
    case 'needs_research':
    case 'ready':
    default:
      if (!l.instagram_handle) {
        return out('needs_handle', 'todo', 'Find their Instagram first',
          'We only email brands with an Instagram page. Find the handle and add it under Edit details.',
          { id: 'fix', label: 'Edit details' }, { reasons, setup });
      }
      if (!hasAudit) {
        return out('needs_audit', 'todo', 'Needs audit',
          'Claude must look at their website and Instagram and write down what it found (the observation, the numbers and 3 to 5 findings).',
          { id: 'audit', label: 'Audit this lead' }, { reasons, setup });
      }
      if (blockers === null) {
        // A list row has no blockers loaded: say the obvious ones from the row itself.
        if (!String(l.email || '').trim()) {
          return out('blocked', 'warn', 'Needs an email address', 'Add their email under Edit details.', { id: 'fix', label: 'Fix it' });
        }
        if (l.geography === 'other') {
          return out('blocked', 'warn', 'Choose a country', 'Country Other has no approved email.', { id: 'fix', label: 'Fix it' });
        }
        if (typeof l.score === 'number' && l.score < 4) {
          return out('blocked', 'warn', `Score ${l.score} of 5: too low to email`, 'It needs at least 4.', { id: 'fix', label: 'Fix it' });
        }
        return out('audit_done', 'todo', 'Audit done: make the emails',
          'Open the lead and press Make emails.', { id: 'queue', label: 'Make emails' });
      }
      if (reasons.length) {
        return out('blocked', 'warn', 'Cannot make the emails yet',
          reasons.length === 1 ? `Because: ${reasons[0]}` : 'Because of the reasons listed below.',
          { id: 'fix', label: 'Fix it' }, { reasons, setup });
      }
      if (setup.length) {
        return out('blocked_setup', 'warn', 'Audit done, waiting for setup',
          `The emails can be made once this is done: ${setup[0]}`, null, { setup });
      }
      return out('audit_done', 'todo', 'Audit done: press Make emails',
        'This writes the first email and the follow-up and builds the PDF so you can read them. Nothing is sent.',
        { id: 'queue', label: 'Make emails' });
  }
}

// The short strip on a lead row: same logic, list data only.
export function rowStrip(lead, opts = {}) {
  const step = nextStep(lead, { ...opts, blockers: null });
  return { tone: step.tone, text: step.title };
}

// Plain names for the status codes (the code itself is under "Details").
export const PLAIN_STATUS = {
  needs_research: 'No Instagram yet', ready: 'Draft', queued: 'Ready to send', sending_1: 'Sending the first email',
  sent_1: 'First email sent', sending_2: 'Sending the follow-up', inactive: 'Finished, no reply',
  replied_manual: 'Replied', bounced: 'Bounced', unsubscribed: 'Opted out', failed: 'Sending failed',
  check_delivery: 'Check if it went out',
};

// Colours per tone, for both the banner and the row strip.
export const TONES = {
  todo: { bg: '#eef2ff', border: '#6366f1', ink: '#3730a3', dot: '#6366f1' },
  ready: { bg: '#ecfdf5', border: '#10b981', ink: '#065f46', dot: '#10b981' },
  wait: { bg: '#f0f9ff', border: '#0ea5e9', ink: '#075985', dot: '#0ea5e9' },
  warn: { bg: '#fffbeb', border: '#f59e0b', ink: '#92400e', dot: '#f59e0b' },
  stop: { bg: '#f8fafc', border: '#94a3b8', ink: '#334155', dot: '#94a3b8' },
  done: { bg: '#fdf4ff', border: '#c026d3', ink: '#86198f', dot: '#c026d3' },
};

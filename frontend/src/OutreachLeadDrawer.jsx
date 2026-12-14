import { useState, useEffect, useCallback, useRef } from 'react';
import {
  X, Loader2, Check, Ban, Wand2, Undo2, RotateCcw, FileText, Archive, ArchiveRestore, Save, Download, ExternalLink,
  ArrowRight, Paperclip, ChevronRight, ChevronDown, Search,
} from 'lucide-react';
import {
  getLead, getAudit, sendingStatus, patchLead, lookupLead, queueLead, unqueueLead, archiveLead, unarchiveLead, deleteLead, retryLead,
  resolveDelivery, pdfBlobUrl, describeSendError,
} from './outreachApi';
import { errText, errCode } from './apiErrors';
import OutreachAuditEditor from './OutreachAuditEditor.jsx';
import OutreachScreenshots from './OutreachScreenshots.jsx';
import LiveAuditPanel from './LiveAuditPanel.jsx';
import { input, btn, solidBtn, LOCKED_STATUSES, wordCount, fmtTime, label, useDialog } from './outreachUi';
import { isGenericEmail, nextStep, TONES, PLAIN_STATUS, missingFields, currentSection, fitLabel, contactLine, statusSentence } from './outreachNext';
import { InlineFix } from './OutreachGuide.jsx';

// One lead, top to bottom: what happens next (one banner, one button), then
// 1 The lead, 2 The audit (what we found), 3 The emails (exactly what they
// will receive) and 4 Send. Editable fields sit under "Edit details" and
// "Edit the audit"; exact technical values under "Details". Every email text
// shown here comes from the server; nothing here writes copy.

const TEXT_FIELDS = [
  ['company', 'Company'], ['contact_name', 'Contact name'], ['contact_role', 'Contact role'],
  ['email', 'Email'], ['website', 'Website'], ['instagram_handle', 'Instagram handle'],
];
const CRITERIA = [
  ['has_instagram', 'Has a readable Instagram profile'],
  ['followers_in_range', '5,000 to 500,000 followers'],
  ['posts_regularly', 'Posts regularly (4 or more in 30 days)'],
  ['sells_d2c', 'Sells direct to consumers'],
  ['brand_visible', 'Brand or revenue visible'],
];
const NUMBER_NAMES = [
  ['followers', 'Followers'], ['following', 'Following'], ['posts_count', 'Posts in total'],
  ['posts_last_30_days', 'Posts in the last 30 days'], ['median_likes', 'Typical likes per post'],
  ['median_comments', 'Typical comments per post'], ['last_post_date', 'Last post'],
];
const SEVERITY = {
  high: ['Big issue', '#b91c1c', '#fee2e2'], medium: ['Worth fixing', '#a15c07', '#fdf3e3'], low: ['Small', '#475569', '#f1f5f9'],
};
const MAX_WORDS = 100;

const ink = 'var(--ink, #1b2236)';
const soft = 'var(--ink-soft, #4a5370)';
const line = 'var(--line, #dfe3ec)';
const card = { background: '#fff', border: `1px solid ${line}`, borderRadius: 12, padding: 14 };
const small = { color: soft, fontSize: 12.5, lineHeight: 1.5 };
const summaryStyle = {
  cursor: 'pointer', color: ink, fontWeight: 600, fontSize: 13.5, display: 'flex', alignItems: 'center', gap: 6,
  listStyle: 'none', userSelect: 'none',
};

function fieldsFrom(lead) {
  const out = Object.fromEntries(TEXT_FIELDS.map(([k]) => [k, lead[k] || '']));
  return {
    ...out, industry: lead.industry || '', geography: lead.geography || 'other',
    revenue_band: lead.revenue_band || 'unknown', sells_d2c: !!lead.sells_d2c, brand_visible: !!lead.brand_visible,
    allow_no_name: !!lead.allow_no_name,
    allow_override: !!lead.allow_override,
  };
}

// A numbered step. Only the step you are on is open; the others fold to one
// line (a tick when done, a short summary) and open with a click. The body
// stays mounted while folded, so unsaved edits are never lost.
function Section({ n, title, hint, id, open, onToggle, done, summary, now, children }) {
  return (
    <section id={id} style={{ display: 'flex', flexDirection: 'column', gap: 10, scrollMarginTop: 12 }}>
      <button type="button" aria-expanded={open} aria-controls={`${id}-body`} onClick={onToggle} style={{
        display: 'flex', gap: 10, alignItems: 'center', textAlign: 'left', width: '100%', cursor: 'pointer', color: ink,
        background: open ? 'transparent' : '#fff', border: open ? '1px solid transparent' : `1px solid ${line}`, borderRadius: 12, padding: open ? '0' : '10px 12px',
      }}>
        <span aria-hidden="true" style={{
          width: 28, height: 28, borderRadius: 999, background: done ? '#0e7a5c' : now ? '#b0185a' : ink, color: '#fff', display: 'inline-flex',
          alignItems: 'center', justifyContent: 'center', fontWeight: 700, fontSize: 13, flexShrink: 0,
        }}>{done ? <Check size={15} /> : n}</span>
        <span style={{ flex: 1, minWidth: 0 }}>
          <span style={{ display: 'block', fontSize: 17, fontFamily: 'var(--display, inherit)', fontWeight: 600 }}>
            {title}{done && <span style={{ color: '#0b5d43', fontSize: 12.5, fontWeight: 700, marginLeft: 8 }}>Done</span>}
          </span>
          {open && hint && <span style={{ ...small, display: 'block', marginTop: 2 }}>{hint}</span>}
          {!open && summary && <span style={{ ...small, display: 'block', marginTop: 2 }}>{summary}</span>}
        </span>
        <ChevronDown size={18} aria-hidden="true" style={{ transform: open ? 'rotate(180deg)' : 'none', color: soft, flexShrink: 0 }} />
      </button>
      <div id={`${id}-body`} hidden={!open} style={{ display: open ? 'flex' : 'none', flexDirection: 'column', gap: 10, paddingLeft: 38 }}>{children}</div>
    </section>
  );
}

// A disclosure ("Edit details", "Edit the audit", "Details") that the
// banner can open from outside.
function Disclosure({ title, open, onToggle, children, dark = false }) {
  return (
    <details open={open} onToggle={(e) => onToggle && onToggle(e.currentTarget.open)}
      style={{ ...card, padding: '10px 14px', ...(dark ? { background: '#0f172a', borderColor: '#0f172a' } : {}) }}>
      <summary style={{ ...summaryStyle, ...(dark ? { color: '#e2e8f0' } : {}) }}>
        <ChevronRight size={15} style={{ transform: open ? 'rotate(90deg)' : 'none', transition: 'transform 120ms' }} />
        {title}
      </summary>
      {/* Always mounted (the browser hides it), so closing never loses unsaved edits. */}
      <div style={{ marginTop: 12 }}>{children}</div>
    </details>
  );
}

function Fact({ name, children }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 }}>
      <span style={{ color: soft, fontSize: 11.5, textTransform: 'uppercase', letterSpacing: 0.4 }}>{name}</span>
      <span style={{ color: ink, fontSize: 13.5, overflowWrap: 'anywhere' }}>{children || <span style={{ color: '#94a3b8' }}>not set</span>}</span>
    </div>
  );
}

// An email exactly as it will be sent: who it goes to, the subject, the text.
function EmailCard({ title, when, to, subject, body, attachment }) {
  const words = wordCount(body);
  return (
    <div style={{ ...card, padding: 0, overflow: 'hidden' }}>
      <div style={{ padding: '10px 14px', borderBottom: `1px solid ${line}`, background: '#f8fafc', display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'baseline' }}>
        <b style={{ color: ink, fontSize: 14 }}>{title}</b>
        <span style={small}>{when}</span>
      </div>
      <div style={{ padding: '10px 14px', display: 'flex', flexDirection: 'column', gap: 4, fontSize: 13 }}>
        <div><span style={{ color: soft }}>To: </span><span style={{ color: ink }}>{to || 'no email address'}</span></div>
        <div><span style={{ color: soft }}>Subject: </span><b style={{ color: ink }}>{subject}</b></div>
      </div>
      <div style={{ whiteSpace: 'pre-wrap', color: ink, fontSize: 14, lineHeight: 1.6, padding: '4px 14px 14px', fontFamily: 'Georgia, \'Times New Roman\', serif' }}>
        {body}
      </div>
      <div style={{ padding: '8px 14px', borderTop: `1px solid ${line}`, display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
        {attachment && <span style={{ ...small, display: 'inline-flex', alignItems: 'center', gap: 4, color: ink }}><Paperclip size={13} /> {attachment}</span>}
        <span style={{ ...small, marginLeft: 'auto', color: words > MAX_WORDS ? '#b91c1c' : soft }}>{words} words (at most {MAX_WORDS})</span>
      </div>
    </div>
  );
}

export default function OutreachLeadDrawer({ leadId, meta, onClose, onChanged, onOpenReplies, onChooseForSend }) {
  const [lead, setLead] = useState(null);
  const [blockers, setBlockers] = useState([]);
  const [warnings, setWarnings] = useState([]);
  const [audits, setAudits] = useState(null);
  const [sending, setSending] = useState(null);
  const [fields, setFields] = useState(null);
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState('');
  const [archiveReason, setArchiveReason] = useState('');
  const [confirmNotSent, setConfirmNotSent] = useState(false);
  const [needsConfirm, setNeedsConfirm] = useState(false);
  const [notSentText, setNotSentText] = useState('');
  const [pdfUrl, setPdfUrl] = useState('');
  const [pdfError, setPdfError] = useState('');
  const [auditDirty, setAuditDirty] = useState(false);
  const [open, setOpen] = useState({ details: false, audit: false, tech: false });
  const [liveRunning, setLiveRunning] = useState(false);
  // Sections the owner opened or folded by hand, valid only for the step they were on.
  const [toggles, setToggles] = useState({ forSection: 0, map: {} });
  // The sha256 of the PDF behind pdfUrl: a requeue, unqueue or edit changes
  // or clears it, and the old link is dropped (its object URL revoked).
  const pdfShaRef = useRef(null);
  const scrollRef = useRef(null);

  const load = useCallback(async () => {
    try {
      const [data, audit] = await Promise.all([getLead(leadId), getAudit(leadId).catch(() => null)]);
      if (pdfShaRef.current !== null && pdfShaRef.current !== (data.lead.pdf_sha256 || '')) {
        pdfShaRef.current = null;
        setPdfUrl('');
      }
      setLead(data.lead);
      setBlockers(data.blockers || []);
      setWarnings(data.warnings || []);
      setFields(fieldsFrom(data.lead));
      setAudits(audit);
    } catch (err) {
      setMessage(errText(err));
    }
    sendingStatus().then(setSending).catch(() => {});
  }, [leadId]);

  useEffect(() => { load(); }, [load]);
  // The PDF object URL lives as long as the drawer shows it.
  useEffect(() => () => { if (pdfUrl) URL.revokeObjectURL(pdfUrl); }, [pdfUrl]);

  // The PDF is shown as soon as it exists (built by Make emails).
  const pdfSha = lead?.pdf_sha256 || '';
  useEffect(() => {
    if (!pdfSha || pdfShaRef.current === pdfSha) return undefined;
    let alive = true;
    setPdfError('');
    pdfBlobUrl(leadId)
      .then((url) => {
        if (!alive) { URL.revokeObjectURL(url); return; }
        pdfShaRef.current = pdfSha;
        setPdfUrl(url);
      })
      .catch((err) => { if (alive) setPdfError(errText(err)); });
    return () => { alive = false; };
  }, [pdfSha, leadId]);

  const fieldsDirty = !!lead && !!fields && JSON.stringify(fields) !== JSON.stringify(fieldsFrom(lead));
  const close = () => {
    if ((fieldsDirty || auditDirty) && !window.confirm('You have unsaved changes. Close anyway and lose them?')) return;
    onClose();
  };

  // Runs an action; refreshes the lead and the list after it either way.
  const run = async (name, fn, describe = errText) => {
    setBusy(name);
    setMessage('');
    try {
      const note = await fn();
      if (note) setMessage(note);
    } catch (err) {
      setMessage(describe(err));
      if (errCode(err) === 'confirm_not_sent') setNeedsConfirm(true);
      // The server knows the mail server accepted it: nothing to confirm.
      if (errCode(err) === 'known_sent') setNotSentText('');
    } finally {
      setBusy('');
      await load();
      if (onChanged) onChanged();
    }
  };

  if (!lead || !fields) {
    return (
      <Shell onClose={onClose}>
        {message ? <div style={{ color: '#b91c1c' }}>{message}</div> : <div style={small}><Loader2 size={14} className="spin" /> Loading...</div>}
      </Shell>
    );
  }

  const locked = LOCKED_STATUSES.includes(lead.status);
  // A recorded touch2_due_at means day 1 went: the doubt is about day 4.
  const day4Doubt = !!lead.touch2_due_at;
  const touchName = day4Doubt ? 'the day 4 follow-up' : 'the day 1 email';
  // A lead with a day 1 on record is never emailed again, so never retried.
  const dayOneOnRecord = !!(lead.touch1_history_id || lead.touch1_message_id);
  const attachPdf = meta?.followup_attach_pdf !== false;
  const day4Body = lead.body_2 && meta?.followup_attach_pdf === false && meta?.day4_pdf_line
    ? lead.body_2.split('\n\n').filter((p) => p.trim() !== meta.day4_pdf_line).join('\n\n')
    : lead.body_2;
  const archived = !!lead.archived_at;
  const industries = meta?.industries || {};
  const country = label(meta?.geographies, lead.geography);
  const score = lead.score_json || {};
  const criteria = score.criteria || {};
  const manual = audits?.manual || null;
  const autoAudit = !manual ? (audits?.effective || null) : null;
  const emailsMade = !!(lead.subject_1 && lead.body_1);
  const step = nextStep(lead, { blockers, hasAudit: !!manual, sending, geographyLabel: country, liveRunning });
  const tone = TONES[step.tone] || TONES.todo;
  const canQueue = ['ready', 'needs_research'].includes(lead.status) && !archived;
  // A missing email, name or Instagram handle is fixed right under the reason that says so.
  const inlineFields = ['ready', 'needs_research'].includes(lead.status) && !archived && !locked ? missingFields(lead, blockers) : [];
  const person = contactLine(lead);
  const fit = fitLabel(lead.score, meta?.min_send_score ?? 4);

  const current = currentSection(step.key);
  const sectionOpen = (n) => (toggles.forSection === current && toggles.map[n] !== undefined ? toggles.map[n] : n === current);
  const toggleSection = (n) => setToggles((t) => ({
    forSection: current, map: { ...(t.forSection === current ? t.map : {}), [n]: !sectionOpen(n) },
  }));
  const SECTION_OF = { 'lead-facts': 1, 'lead-audit': 2, 'lead-emails': 3, 'lead-send': 4 };
  const goTo = (id, patch) => {
    if (patch) setOpen((o) => ({ ...o, ...patch }));
    if (SECTION_OF[id]) setToggles((t) => ({ forSection: current, map: { ...(t.forSection === current ? t.map : {}), [SECTION_OF[id]]: true } }));
    setTimeout(() => document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 60);
  };

  const saveFields = () => run('save', async () => {
    const changed = Object.fromEntries(Object.entries(fields).filter(([k, v]) => v !== fieldsFrom(lead)[k]));
    const res = await patchLead(lead.id, changed);
    return res.unqueued ? 'Saved. The emails had been made, so the lead is back to draft: press Make emails again.' : 'Saved.';
  });
  // The contact the audit found (never applied over an address you typed until you press this).
  const found = manual?.contact && Object.keys(manual.contact).length ? manual.contact : null;
  const foundUsable = !!(found && found.email && found.name && !found.generic && found.email_source_url);
  const foundSame = !!(found && found.email && (lead.email || '').toLowerCase() === found.email.toLowerCase()
    && (lead.contact_name || '') === (found.name || ''));
  const size = manual?.company_size && manual.company_size.band ? manual.company_size : null;
  const useContact = () => run('contact', async () => {
    await patchLead(lead.id, { email: found.email, contact_name: found.name, contact_role: found.role || '' });
    return `Now emailing ${found.name} at ${found.email}. If the emails were made, press Make emails again.`;
  });
  const useSize = () => run('size', async () => {
    await patchLead(lead.id, { revenue_band: size.band });
    return 'Revenue set from the audit.';
  });
  const queue = () => run('queue', async () => {
    await queueLead(lead.id);
    goTo('lead-emails');
    return 'Emails made: read them in step 3. Nothing is sent until you send a group.';
  }, describeSendError);
  const unqueue = () => run('unqueue', async () => { await unqueueLead(lead.id); return 'Back to draft: the emails and PDF were cleared. Change what you need, then press Make emails again.'; });
  const archive = () => run('archive', async () => { await archiveLead(lead.id, archiveReason); return 'Archived (kept, never deleted).'; });
  const remove = async () => {
    if (!window.confirm(`Delete ${lead.company || 'this lead'} for good?

Its audit and screenshots go too. This cannot be undone. (Only leads that were never emailed can be deleted.)`)) return;
    setBusy('delete');
    setMessage('');
    try {
      await deleteLead(lead.id);
      if (onChanged) onChanged();
      close();
    } catch (err) {
      setMessage(errText(err));
      setBusy('');
    }
  };
  const unarchive = () => run('unarchive', async () => { await unarchiveLead(lead.id); return 'Unarchived.'; });
  const retry = async () => {
    if (!window.confirm('Check every rule again and make the emails again? Nothing is sent until you send a group.')) return;
    setBusy('retry');
    setMessage('');
    try {
      await retryLead(lead.id, confirmNotSent);
      setMessage('Emails made again. It goes out only in a send group you start.');
      setNeedsConfirm(false);
      setConfirmNotSent(false);
    } catch (err) {
      setMessage(describeSendError(err));
      if (errCode(err) === 'confirm_not_sent') setNeedsConfirm(true);
    } finally {
      setBusy('');
      await load();
      if (onChanged) onChanged();
    }
  };
  const resolveSent = () => {
    if (!window.confirm('Mark this email as sent? Do this only when the outreach mailbox Sent folder shows it.')) return;
    run('resolve', async () => {
      const updated = await resolveDelivery(lead.id, 'sent');
      return `Recorded as sent (${label(meta?.statuses, updated.status)}).`;
    });
  };
  const resolveNotSent = () => run('resolve', async () => {
    const updated = await resolveDelivery(lead.id, 'not_sent', notSentText);
    setNotSentText('');
    return updated.status === 'inactive'
      ? 'Recorded as not sent. The sequence is over (Inactive): nothing more goes to this person.'
      : 'Recorded as not sent. The lead is Failed; you can retry it.';
  });

  // The banner's one button.
  const primary = () => {
    const id = step.action?.id;
    if (id === 'queue') return queue();
    if (id === 'unarchive') return unarchive();
    if (id === 'audit') return goTo('lead-audit', { audit: true });
    if (id === 'fix') return goTo('lead-facts', { details: true });
    if (id === 'read') return goTo('lead-emails');
    if (id === 'send' || id === 'resolve' || id === 'retry') return goTo('lead-send');
    if (id === 'reply' && onOpenReplies) return onOpenReplies();
    return undefined;
  };
  const primaryBusy = busy && ((step.action?.id === 'queue' && busy === 'queue') || (step.action?.id === 'unarchive' && busy === 'unarchive'));

  const showConfirmBox = lead.status === 'failed' && (needsConfirm || lead.reached_transport);
  const set = (k, v) => setFields((f) => ({ ...f, [k]: v }));
  const numbers = manual?.numbers || autoAudit?.numbers || {};
  const shownNumbers = NUMBER_NAMES.filter(([k]) => numbers[k] !== null && numbers[k] !== undefined && numbers[k] !== '');

  return (
    <Shell onClose={close} scrollRef={scrollRef} title={`${lead.company || lead.instagram_handle || lead.email || `Lead ${lead.id}`}`}
      sub={[lead.instagram_handle && `@${lead.instagram_handle}`, country, industries[lead.industry]].filter(Boolean).join('  ·  ')}>

      <div role="status" style={{ background: tone.bg, border: `1.5px solid ${tone.border}`, borderRadius: 14, padding: 16, display: 'flex', flexDirection: 'column', gap: 8 }}>
        <div style={{ fontSize: 11.5, fontWeight: 700, letterSpacing: 0.6, textTransform: 'uppercase', color: tone.ink, opacity: 0.8 }}>What happens next</div>
        <div style={{ fontSize: 20, fontWeight: 650, color: tone.ink, fontFamily: 'var(--display, inherit)' }}>{step.title}</div>
        <div style={{ color: ink, fontSize: 14, lineHeight: 1.5 }}>{step.text}</div>
        {step.reasons.length > 1 && (
          <ul style={{ margin: 0, paddingLeft: 18, color: ink, fontSize: 13.5, lineHeight: 1.5 }}>
            {step.reasons.map((r, i) => <li key={i}>{r}</li>)}
          </ul>
        )}
        {lead.email && isGenericEmail(lead.email) && (
          <div role="note" style={{ background: '#fff7ed', border: '1px solid #fdba74', borderRadius: 10, padding: '8px 12px', fontSize: 13.5, color: '#7c2d12', lineHeight: 1.5 }}>
            <b>Warning:</b> {lead.email} is a shared inbox. You can still send, and the email will start "Hi there,". It may not reach a person, so replies are less likely than with a named founder or marketing head.
          </div>
        )}
        {lead.website && (!lead.instagram_handle || !lead.email) && !LOCKED_STATUSES.includes(lead.status) && (
          <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
            <button type="button" style={{ ...solidBtn('#0e7a5c', !!busy), padding: '12px 22px', fontSize: 15, borderRadius: 12 }} disabled={!!busy}
              onClick={() => run('lookup', async () => (await lookupLead(lead.id)).message)}>
              {busy === 'lookup' ? <Loader2 size={16} className="spin" /> : <Search size={16} />} Look it up from their website
            </button>
            <span style={{ fontSize: 13, color: ink }}>Reads {lead.website} for the Instagram link and an email. It only fills what is empty.</span>
          </div>
        )}
        {inlineFields.length > 0 && (
          <InlineFix key={`${lead.id}-${inlineFields.join()}`} lead={lead} fields={inlineFields} busy={busy === 'fix'} disabled={!!busy && busy !== 'fix'}
            onSave={(patch) => run('fix', async () => {
              const res = await patchLead(lead.id, patch);
              return res.unqueued ? 'Saved. The emails had been made, so the lead is back to draft: press Make emails again.' : 'Saved.';
            })} />
        )}
        {step.setup.length > 0 && step.key !== 'blocked_setup' && (
          <div style={{ ...small, color: tone.ink }}>Also needed before anything can be sent (app setup, not this lead): {step.setup.join(' ')}</div>
        )}
        {step.action && !(step.action.id === 'fix' && inlineFields.length > 0) && (
          <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', marginTop: 2 }}>
            <button type="button" style={{ ...solidBtn(tone.border === '#94a3b8' ? '#475569' : tone.ink, !!busy), padding: '14px 28px', fontSize: 17, borderRadius: 12 }} disabled={!!busy} onClick={primary}>
              {primaryBusy ? <Loader2 size={18} className="spin" /> : <ArrowRight size={18} />} {step.action.label}
            </button>
          </div>
        )}
      </div>

      {message && <div style={{ ...card, padding: 10, color: busy ? soft : '#7c2d12', background: '#fff7ed', borderColor: '#fdba74', fontSize: 13.5 }}>{message}</div>}

      <Section n={1} id="lead-facts" title="The lead" hint="Who they are and whether they fit (the score needs 4 of 5 to send)."
        open={sectionOpen(1)} onToggle={() => toggleSection(1)} now={current === 1}
        done={step.reasons.length === 0 && !!lead.instagram_handle && !!lead.email && fit.good}
        summary={`${person.text} · ${lead.email || 'no email'} · ${fit.text}`}>
        <div style={{ ...card, display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(170px, 1fr))', gap: 12 }}>
          <Fact name="Contact">{[lead.contact_name, lead.contact_role].filter(Boolean).join(', ')}</Fact>
          <Fact name="Email">{lead.email}</Fact>
          <Fact name="Website">{lead.website && <a href={/^https?:\/\//i.test(lead.website) ? lead.website : `https://${lead.website}`} target="_blank" rel="noreferrer">{lead.website}</a>}</Fact>
          <Fact name="Instagram">{lead.instagram_handle && <a href={`https://www.instagram.com/${lead.instagram_handle}/`} target="_blank" rel="noreferrer">@{lead.instagram_handle}</a>}</Fact>
          <Fact name="Industry">{industries[lead.industry] || (lead.industry ? `Not approved: ${lead.industry}` : '')}</Fact>
          <Fact name="Country">{country}</Fact>
          <Fact name="Revenue">{label(meta?.revenue_bands, lead.revenue_band)}</Fact>
          <Fact name="Status">{PLAIN_STATUS[lead.status] || label(meta?.statuses, lead.status)}{archived ? `, archived (${label(meta?.archive_reasons, lead.archived_reason)})` : ''}</Fact>
        </div>
        {(found || size) && (
          <div style={{ ...card, display: 'flex', flexDirection: 'column', gap: 8 }}>
            <b style={{ color: ink, fontSize: 14 }}>Found by the audit (public pages only)</b>
            {found && (
              <div style={{ ...small, display: 'flex', flexDirection: 'column', gap: 4 }}>
                <span>
                  <b style={{ color: ink }}>{found.name || 'No name found'}</b>{found.role ? `, ${found.role}` : ''}
                  {found.email ? <> · {found.email}{found.generic ? ' (a shared inbox, not a person: keep looking)' : ''}</> : ' · no email listed'}
                </span>
                <span>
                  {found.email_source_url && <a href={found.email_source_url} target="_blank" rel="noreferrer">Where the email is written</a>}
                  {found.linkedin_url && <>{found.email_source_url ? ' · ' : ''}<a href={found.linkedin_url} target="_blank" rel="noreferrer">LinkedIn</a></>}
                </span>
                {found.notes && <span>{found.notes}</span>}
                {foundUsable && !foundSame && !locked && !archived && (
                  <span>
                    <button type="button" style={btn('#4338ca', !!busy)} disabled={!!busy} onClick={useContact}
                      title="Puts this name, role and email on the lead. Replaces the email now on the lead.">
                      {busy === 'contact' ? <Loader2 size={13} className="spin" /> : <Check size={13} />} Use this contact
                    </button>
                  </span>
                )}
                {foundUsable && foundSame && <span style={{ color: '#0e7a5c' }}>This contact is already on the lead.</span>}
              </div>
            )}
            {size && (
              <div style={{ ...small, display: 'flex', flexDirection: 'column', gap: 4 }}>
                <span>
                  <b style={{ color: ink }}>Size: {label(meta?.revenue_bands, size.band)}</b>{size.evidence ? `. ${size.evidence}` : ''}
                  {size.source_url && <> · <a href={size.source_url} target="_blank" rel="noreferrer">Source</a></>}
                </span>
                {size.band !== 'unknown' && size.band !== lead.revenue_band && !locked && !archived && (
                  <span>
                    <button type="button" style={btn('#4338ca', !!busy)} disabled={!!busy} onClick={useSize}>
                      {busy === 'size' ? <Loader2 size={13} className="spin" /> : <Check size={13} />} Set revenue to this
                    </button>
                  </span>
                )}
              </div>
            )}
          </div>
        )}
        <div style={{ ...card, display: 'flex', flexDirection: 'column', gap: 6 }}>
          <b style={{ color: ink, fontSize: 14 }}>
            Score {lead.score ?? 0} of 5{' '}
            <span style={{ color: (lead.score || 0) >= (meta?.min_send_score ?? 4) ? '#0e7a5c' : '#a15c07', fontWeight: 600, fontSize: 13 }}>
              {(lead.score || 0) >= (meta?.min_send_score ?? 4) ? 'good enough to email' : `needs ${meta?.min_send_score ?? 4} to email`}
            </span>
          </b>
          <ul style={{ margin: 0, padding: 0, listStyle: 'none', display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(230px, 1fr))', gap: 3 }}>
            {CRITERIA.map(([k, name]) => (
              <li key={k} style={{ fontSize: 13, color: criteria[k] ? '#0e7a5c' : '#94a3b8', display: 'flex', gap: 6, alignItems: 'center' }}>
                {criteria[k] ? <Check size={14} /> : <X size={14} />} {name}
              </li>
            ))}
          </ul>
        </div>
        <Disclosure title="Edit details" open={open.details} onToggle={(v) => setOpen((o) => ({ ...o, details: v }))}>
          <fieldset disabled={locked || !!busy} style={{ border: 'none', padding: 0, margin: 0, display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(200px, 1fr))', gap: 10 }}>
            {TEXT_FIELDS.map(([k, name]) => (
              <label key={k} style={{ ...small, display: 'flex', flexDirection: 'column', gap: 4 }}>
                {name}
                <input style={input} value={fields[k]} onChange={(e) => set(k, e.target.value)} />
              </label>
            ))}
            <label style={{ ...small, display: 'flex', flexDirection: 'column', gap: 4 }}>
              Industry
              <select style={input} value={fields.industry} onChange={(e) => set('industry', e.target.value)}>
                {!industries[fields.industry] && <option value={fields.industry}>{fields.industry ? `Not approved: ${fields.industry}` : 'Choose an industry'}</option>}
                {Object.entries(industries).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
            </label>
            <label style={{ ...small, display: 'flex', flexDirection: 'column', gap: 4 }}>
              Country
              <select style={input} value={fields.geography} onChange={(e) => set('geography', e.target.value)}>
                {Object.entries(meta?.geographies || {}).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
            </label>
            <label style={{ ...small, display: 'flex', flexDirection: 'column', gap: 4 }}>
              Revenue
              <select style={input} value={fields.revenue_band} onChange={(e) => set('revenue_band', e.target.value)}>
                {Object.entries(meta?.revenue_bands || {}).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
            </label>
            <label style={{ ...small, display: 'flex', gap: 8, alignItems: 'center' }}>
              <input type="checkbox" checked={fields.sells_d2c} onChange={(e) => set('sells_d2c', e.target.checked)} /> Sells direct to consumers
            </label>
            <label style={{ ...small, display: 'flex', gap: 8, alignItems: 'center' }}>
              <input type="checkbox" checked={fields.brand_visible} onChange={(e) => set('brand_visible', e.target.checked)} /> Brand or revenue visible
            </label>
            <label style={{ ...small, display: 'flex', gap: 8, alignItems: 'center' }}>
              <input type="checkbox" checked={fields.allow_no_name} onChange={(e) => set('allow_no_name', e.target.checked)} /> Email without a name (greeting "Hi there,")
            </label>
            <label style={{ ...small, display: 'flex', gap: 8, alignItems: 'center', color: '#7c2d12', fontWeight: 600 }}>
              <input type="checkbox" checked={fields.allow_override} onChange={(e) => set('allow_override', e.target.checked)} /> Send anyway: ignore the industry, score and company size rules for this lead (my decision)
            </label>
          </fieldset>
          {locked && <div style={{ ...small, marginTop: 8 }}>This lead is being emailed, so its details cannot change now.</div>}
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginTop: 10 }}>
            {!locked && (
              <button type="button" style={btn('#0e7a5c', !fieldsDirty || !!busy)} disabled={!fieldsDirty || !!busy} onClick={saveFields}>
                {busy === 'save' ? <Loader2 size={13} className="spin" /> : <Save size={13} />} Save details
              </button>
            )}
            <span style={{ flex: 1 }} />
            {archived ? (
              <button type="button" style={btn('#0e7a5c', !!busy)} disabled={!!busy} onClick={unarchive}><ArchiveRestore size={13} /> Unarchive</button>
            ) : (
              <>
                <select style={input} value={archiveReason} onChange={(e) => setArchiveReason(e.target.value)} disabled={locked}>
                  <option value="">Not a fit? Archive it because...</option>
                  {Object.entries(meta?.archive_reasons || {}).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                </select>
                <button type="button" style={btn('#b91c1c', !!busy || !archiveReason || locked)} disabled={!!busy || !archiveReason || locked} onClick={archive}>
                  <Archive size={13} /> Archive
                </button>
              </>
            )}
            {!locked && !['sent_1', 'sent_2', 'sending_1', 'sending_2', 'check_delivery', 'replied', 'inactive'].includes(lead.status) && (
              <button type="button" style={btn('#7f1d1d', !!busy)} disabled={!!busy} onClick={remove}>
                {busy === 'delete' ? <Loader2 size={13} className="spin" /> : <X size={13} />} Delete lead
              </button>
            )}
          </div>
        </Disclosure>
      </Section>

      <Section n={2} id="lead-audit" title="The audit (what we found)"
        hint="Claude looks at the website and the public Instagram, records only numbers it can see, and writes one observation plus 3 to 5 findings."
        open={sectionOpen(2)} onToggle={() => toggleSection(2)} now={current === 2} done={!!manual}
        summary={manual ? `${(manual.findings || []).length} findings, audited ${String(manual.audited_on || '').slice(0, 10)}` : 'Not done yet'}>
        <LiveAuditPanel lead={lead} onRunningChange={setLiveRunning} onFinished={() => { load(); if (onChanged) onChanged(); }} />
        {!manual && (
          <div style={{ ...card, display: 'flex', flexDirection: 'column', gap: 6 }}>
            <b style={{ color: ink, fontSize: 14 }}>No audit yet</b>
            <div style={small}>
              The emails are built from the audit, so this comes first. Press Audit with Claude above, or open "Write the audit" below to write it by hand
              {autoAudit && (autoAudit.findings || []).length > 0 ? '; the automatic first check already suggests some issues to look at.' : '.'}
            </div>
            {autoAudit && (autoAudit.findings || []).length > 0 && (
              <ul style={{ margin: 0, paddingLeft: 18, ...small, color: ink }}>
                {autoAudit.findings.slice(0, 5).map((f, i) => <li key={i}>{f.label}</li>)}
              </ul>
            )}
          </div>
        )}
        {manual && (
          <div style={{ ...card, display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div>
              <div style={{ color: soft, fontSize: 11.5, textTransform: 'uppercase', letterSpacing: 0.4 }}>The observation (used in the first email)</div>
              <blockquote style={{ margin: '4px 0 0', padding: '6px 12px', borderLeft: '3px solid var(--rasp, #b0185a)', color: ink, fontSize: 14.5, lineHeight: 1.5 }}>
                {manual.brand_observation || <span style={{ color: '#94a3b8' }}>not written yet</span>}
              </blockquote>
            </div>
            <ol style={{ margin: 0, paddingLeft: 20, display: 'flex', flexDirection: 'column', gap: 8 }}>
              {(manual.findings || []).map((f, i) => {
                const [sevName, sevInk, sevBg] = SEVERITY[f.severity] || SEVERITY.low;
                return (
                  <li key={i} style={{ color: ink, fontSize: 13.5, lineHeight: 1.45 }}>
                    <span style={{ fontWeight: 650 }}>{f.label}</span>{' '}
                    <span style={{ background: sevBg, color: sevInk, borderRadius: 999, padding: '1px 8px', fontSize: 11.5, fontWeight: 600 }}>{sevName}</span>
                    {f.detail && <div style={{ ...small, color: '#334155' }}>{f.detail}</div>}
                  </li>
                );
              })}
            </ol>
            <div style={small}>Audited by {manual.auditor || 'someone'} on {String(manual.audited_on || '').slice(0, 10)}.</div>
          </div>
        )}
        {shownNumbers.length > 0 && (
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            {shownNumbers.map(([k, name]) => (
              <span key={k} style={{ border: `1px solid ${line}`, background: '#fff', borderRadius: 999, padding: '3px 10px', fontSize: 12.5, color: ink }}>
                <span style={{ color: soft }}>{name}: </span><b>{typeof numbers[k] === 'number' ? numbers[k].toLocaleString('en-IN') : String(numbers[k]).slice(0, 10)}</b>
              </span>
            ))}
            {!manual && <span style={small}>(from the automatic check, to be confirmed)</span>}
          </div>
        )}
        <div style={card}>
          <OutreachScreenshots leadId={lead.id} audit={manual} readOnly={locked} onChanged={() => { load(); if (onChanged) onChanged(); }} />
        </div>
        <Disclosure dark title={manual ? 'Edit the audit' : 'Write the audit'} open={open.audit} onToggle={(v) => setOpen((o) => ({ ...o, audit: v }))}>
          <OutreachAuditEditor key={lead.id} lead={lead} onDirty={setAuditDirty} onSaved={() => { load(); if (onChanged) onChanged(); }} />
        </Disclosure>
      </Section>

      <Section n={3} id="lead-emails" title="The emails (exactly what they will receive)"
        hint="Day 1 is the first email. Day 4 is one follow-up sent 4 days later, only if they have not replied. There is never a third email."
        open={sectionOpen(3)} onToggle={() => toggleSection(3)} now={current === 3} done={emailsMade}
        summary={emailsMade ? 'First email and follow-up written. Open to read them.' : 'Not made yet'}>
        {!emailsMade && (
          <div style={{ ...card, ...small }}>
            Not made yet. Once the audit is done, press <b>Make emails</b>: it writes both emails and the PDF here for you to read. Nothing is sent.
          </div>
        )}
        {emailsMade && (
          <EmailCard title="First email" when="day 1, when you press Send" to={lead.email} subject={lead.subject_1} body={lead.body_1} />
        )}
        {lead.subject_2 && lead.body_2 && (
          <EmailCard title="Follow-up" when="day 4, only if they have not replied" to={lead.email} subject={lead.subject_2} body={day4Body}
            attachment={attachPdf ? 'The audit PDF is attached' : 'No PDF attached (switched off in settings)'} />
        )}
        {lead.pdf_sha256 && (
          <div style={{ ...card, display: 'flex', flexDirection: 'column', gap: 8 }}>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
              <FileText size={16} color={ink} />
              <b style={{ color: ink, fontSize: 14 }}>The audit PDF</b>
              <span style={small}>{attachPdf ? 'attached to the follow-up' : 'not attached (switched off)'}</span>
              {pdfUrl && (
                <span style={{ marginLeft: 'auto', display: 'flex', gap: 6 }}>
                  <a href={pdfUrl} target="_blank" rel="noreferrer" style={{ ...btn('#4338ca'), textDecoration: 'none' }}><ExternalLink size={13} /> Open</a>
                  <a href={pdfUrl} download={`outreach-lead-${lead.id}-audit.pdf`} style={{ ...btn('#4338ca'), textDecoration: 'none' }}><Download size={13} /> Download</a>
                </span>
              )}
            </div>
            {pdfUrl ? (
              <iframe title="Audit PDF preview" src={pdfUrl} style={{ width: '100%', height: 460, border: `1px solid ${line}`, borderRadius: 8, background: '#f8fafc' }} />
            ) : (
              <div style={small}>{pdfError ? `The PDF could not be loaded: ${pdfError}` : <><Loader2 size={13} className="spin" /> Loading the PDF...</>}</div>
            )}
          </div>
        )}
      </Section>

      <Section n={4} id="lead-send" title="Send" hint="Emails only go out when you press Send on the Review & send page, after choosing who goes."
        open={sectionOpen(4)} onToggle={() => toggleSection(4)} now={current === 4} done={!!lead.touch1_sent_at}
        summary={lead.touch1_sent_at ? `First email sent ${fmtTime(lead.touch1_sent_at)}` : statusSentence(lead, { sending })}>
        {canQueue && (
          <div style={{ ...card, display: 'flex', flexDirection: 'column', gap: 8 }}>
            <div style={small}>First make the emails, then read them in step 3.</div>
            <div>
              <button type="button" style={solidBtn('#0e7a5c', !!busy || blockers.length > 0)} disabled={!!busy || blockers.length > 0} onClick={queue}
                title="Writes the first email and the follow-up and builds the PDF. Sends nothing.">
                {busy === 'queue' ? <Loader2 size={14} className="spin" /> : <Wand2 size={14} />} Make emails
              </button>
            </div>
            {blockers.length > 0 && <div style={small}>Not possible yet: see "What happens next" at the top for why.</div>}
            {warnings.map((w) => <div key={w} style={{ ...small, color: '#9a5b00' }}>Heads up: {w}</div>)}
          </div>
        )}
        {lead.status === 'queued' && (
          <div style={{ ...card, display: 'flex', flexDirection: 'column', gap: 8 }}>
            <b style={{ color: ink, fontSize: 14 }}>Ready to send</b>
            <ol style={{ margin: 0, paddingLeft: 20, color: ink, fontSize: 13.5, lineHeight: 1.6 }}>
              <li>Read both emails and the PDF in step 3.</li>
              <li>Press <b>Choose it for sending</b> below (or close this panel and tick it on the page).</li>
              <li>On the <b>Send the first emails</b> card at the top of the page, read the sentence and press the green button.</li>
            </ol>
            {onChooseForSend && lead.geography !== 'other' && (
              <div>
                <button type="button" style={{ ...solidBtn('#0e7a5c', !!busy), padding: '10px 18px', fontSize: 15 }} disabled={!!busy} onClick={() => onChooseForSend(lead)}>
                  <ArrowRight size={15} /> Choose it for sending
                </button>
              </div>
            )}
            <div style={small}>They go out one at a time, a few minutes apart, and every rule is checked again just before each one.</div>
            <div>
              <button type="button" style={btn('#a15c07', !!busy)} disabled={!!busy} onClick={unqueue}
                title="Clears the emails and the PDF so you can change the lead or the audit.">
                {busy === 'unqueue' ? <Loader2 size={13} className="spin" /> : <Undo2 size={13} />} Back to draft
              </button>
            </div>
          </div>
        )}
        {lead.touch1_sent_at && (
          <div style={{ ...card, display: 'flex', flexDirection: 'column', gap: 4, fontSize: 13.5, color: ink }}>
            <div><Check size={14} color="#0e7a5c" style={{ verticalAlign: 'middle' }} /> First email sent {fmtTime(lead.touch1_sent_at)}</div>
            {lead.touch2_sent_at
              ? <div><Check size={14} color="#0e7a5c" style={{ verticalAlign: 'middle' }} /> Follow-up sent {fmtTime(lead.touch2_sent_at)}</div>
              : lead.touch2_due_at && <div style={{ color: soft }}>Follow-up due {fmtTime(lead.touch2_due_at)}, only if they have not replied</div>}
            {lead.inactive_reason && <div style={{ color: soft }}>{lead.inactive_reason}</div>}
          </div>
        )}

        {lead.status === 'check_delivery' && (
          <div style={{ ...card, borderColor: '#f59e0b', display: 'flex', flexDirection: 'column', gap: 8 }}>
            <b style={{ color: ink }}>Check delivery: {touchName}</b>
            <div style={{ ...small, color: '#92400e' }}>
              It is not certain {touchName} went out. Look at History and the outreach mailbox Sent folder, then record what
              you found. Nothing is sent from here.
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
              <button type="button" style={btn('#0e7a5c', !!busy)} disabled={!!busy} onClick={resolveSent}><Check size={13} /> It was sent</button>
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
              <input style={{ ...input, width: 140 }} placeholder="Type NOT SENT" value={notSentText}
                onChange={(e) => setNotSentText(e.target.value)} />
              <button type="button" style={btn('#b91c1c', !!busy || notSentText.trim().toLowerCase() !== 'not sent')}
                disabled={!!busy || notSentText.trim().toLowerCase() !== 'not sent'} onClick={resolveNotSent}>
                <Ban size={13} /> It was not sent
              </button>
            </div>
            <div style={small}>
              {day4Doubt
                ? 'Not sent only after you checked: it ends the sequence (Inactive). The day 4 follow-up is never sent later and nothing else goes to this person.'
                : 'Not sent only after you checked: the lead then becomes Failed and can be retried, which emails this person.'}
            </div>
          </div>
        )}

        {lead.status === 'failed' && (
          <div style={{ ...card, borderColor: '#f87171', display: 'flex', flexDirection: 'column', gap: 8 }}>
            <b style={{ color: ink }}>Sending failed</b>
            {lead.last_error && <div style={{ ...small, color: '#b91c1c' }}>{lead.last_error}</div>}
            {dayOneOnRecord && (
              <div style={small}>Day 1 is on record for this lead, so it is never emailed again: there is no retry.</div>
            )}
            {!dayOneOnRecord && showConfirmBox && (
              <label style={{ display: 'flex', gap: 8, color: '#92400e', fontSize: 12.5, alignItems: 'flex-start' }}>
                <input type="checkbox" checked={confirmNotSent} onChange={(e) => setConfirmNotSent(e.target.checked)} />
                This send reached the mail server. I checked History and the outreach mailbox Sent folder: it was not sent.
              </label>
            )}
            {!dayOneOnRecord && (
              <button type="button" style={{ ...btn('#a15c07', !!busy || (showConfirmBox && !confirmNotSent)), alignSelf: 'flex-start' }}
                disabled={!!busy || (showConfirmBox && !confirmNotSent)} onClick={retry}>
                <RotateCcw size={13} /> Try again (make the emails again)
              </button>
            )}
          </div>
        )}
      </Section>

      <Disclosure title="Details (exact values, for checking)" open={open.tech} onToggle={(v) => setOpen((o) => ({ ...o, tech: v }))}>
        <dl style={{ margin: 0, display: 'grid', gridTemplateColumns: 'max-content 1fr', gap: '4px 14px', fontSize: 12.5, color: ink }}>
          {[
            ['Lead ID', lead.id], ['Status code', lead.status], ['Found via', lead.source], ['Added', fmtTime(lead.created_at)],
            ['Emails made', fmtTime(lead.queued_at)], ['Send group ID', lead.batch_id], ['Email version', lead.variant_1],
            ['PDF fingerprint', lead.pdf_sha256 && `${lead.pdf_sha256.slice(0, 16)}...`], ['Last error', lead.last_error],
            ['Score notes', (score.reasons || []).join(' ')],
          ].filter(([, v]) => v !== null && v !== undefined && v !== '').map(([k, v]) => (
            <div key={k} style={{ display: 'contents' }}><dt style={{ color: soft }}>{k}</dt><dd style={{ margin: 0, overflowWrap: 'anywhere' }}>{String(v)}</dd></div>
          ))}
        </dl>
      </Disclosure>
    </Shell>
  );
}

// The drawer: a modal dialog that takes focus, closes on Escape and gives
// focus back to the row that opened it.
function Shell({ title, sub, onClose, children, scrollRef }) {
  const ref = useDialog(onClose);
  return (
    <div style={{ position: 'fixed', inset: 0, background: 'rgba(15,23,42,0.45)', zIndex: 30, display: 'flex', justifyContent: 'flex-end' }}
      onClick={onClose}>
      <div ref={ref} tabIndex={-1} role="dialog" aria-modal="true" aria-label={title || 'Outreach lead'}
        style={{ width: 'min(780px, 98vw)', background: 'var(--canvas, #f2f4f8)', borderLeft: `1px solid ${line}`, display: 'flex', flexDirection: 'column', color: ink, outline: 'none', fontFamily: 'var(--body, inherit)' }}
        onClick={(e) => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 10, padding: '16px 22px', background: '#fff', borderBottom: `1px solid ${line}` }}>
          <div style={{ minWidth: 0 }}>
            <h3 style={{ margin: 0, color: ink, fontSize: 22, fontFamily: 'var(--display, inherit)', fontWeight: 600 }}>{title || 'Outreach lead'}</h3>
            {sub && <div style={{ ...small, marginTop: 2 }}>{sub}</div>}
          </div>
          <button type="button" style={{ background: 'transparent', border: 'none', color: soft, cursor: 'pointer', padding: 4 }} onClick={onClose} title="Close" aria-label="Close"><X size={20} /></button>
        </div>
        <div ref={scrollRef} style={{ overflowY: 'auto', padding: '18px 22px 40px', display: 'flex', flexDirection: 'column', gap: 22 }}>
          {children}
        </div>
      </div>
    </div>
  );
}

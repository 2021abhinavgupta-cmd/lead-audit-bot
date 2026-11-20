import { useState, useEffect, useCallback, useRef } from 'react';
import { X, Loader2, Check, Ban, ListPlus, ListMinus, RotateCcw, FileText, Archive, ArchiveRestore, Save } from 'lucide-react';
import {
  getLead, patchLead, queueLead, unqueueLead, archiveLead, unarchiveLead, retryLead, resolveDelivery, pdfBlobUrl,
  describeSendError,
} from './outreachApi';
import { errText, errCode } from './apiErrors';
import OutreachAuditEditor from './OutreachAuditEditor.jsx';
import { darkInput, btn, LOCKED_STATUSES, wordCount, fmtTime, label, useDialog } from './outreachUi';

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
const MAX_WORDS = 100;

const panel = { border: '1px solid rgba(255,255,255,0.12)', borderRadius: 10, padding: 12, display: 'flex', flexDirection: 'column', gap: 8 };
const h4 = { margin: 0, color: '#e2e8f0', fontSize: 14 };
const muted = { color: '#94a3b8', fontSize: 12 };

function fieldsFrom(lead) {
  const out = Object.fromEntries(TEXT_FIELDS.map(([k]) => [k, lead[k] || '']));
  return {
    ...out, industry: lead.industry || '', geography: lead.geography || 'other',
    revenue_band: lead.revenue_band || 'unknown', sells_d2c: !!lead.sells_d2c, brand_visible: !!lead.brand_visible,
  };
}

function CopyPreview({ title, subject, body }) {
  const words = wordCount(body);
  return (
    <div style={panel}>
      <h4 style={h4}>{title}</h4>
      <div style={{ color: '#e2e8f0', fontSize: 13 }}><span style={muted}>Subject: </span>{subject}</div>
      <div style={{ whiteSpace: 'pre-wrap', color: '#e2e8f0', fontSize: 13, lineHeight: 1.5, background: 'rgba(15,23,42,0.6)', padding: 10, borderRadius: 8 }}>
        {body}
      </div>
      <div style={{ ...muted, color: words > MAX_WORDS ? '#fca5a5' : '#94a3b8' }}>{words} words (at most {MAX_WORDS})</div>
    </div>
  );
}

export default function OutreachLeadDrawer({ leadId, meta, onClose, onChanged }) {
  const [lead, setLead] = useState(null);
  const [blockers, setBlockers] = useState([]);
  const [fields, setFields] = useState(null);
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState('');
  const [archiveReason, setArchiveReason] = useState('');
  const [confirmNotSent, setConfirmNotSent] = useState(false);
  const [needsConfirm, setNeedsConfirm] = useState(false);
  const [notSentText, setNotSentText] = useState('');
  const [pdfUrl, setPdfUrl] = useState('');
  const [auditDirty, setAuditDirty] = useState(false);
  // The sha256 of the PDF behind pdfUrl: a requeue, unqueue or edit changes
  // or clears it, and the old link is dropped (its object URL revoked).
  const pdfShaRef = useRef(null);

  const load = useCallback(async () => {
    try {
      const data = await getLead(leadId);
      if (pdfShaRef.current !== null && pdfShaRef.current !== (data.lead.pdf_sha256 || '')) {
        pdfShaRef.current = null;
        setPdfUrl('');
      }
      setLead(data.lead);
      setBlockers(data.blockers || []);
      setFields(fieldsFrom(data.lead));
    } catch (err) {
      setMessage(errText(err));
    }
  }, [leadId]);

  useEffect(() => { load(); }, [load]);
  // The PDF object URL lives as long as the drawer shows it.
  useEffect(() => () => { if (pdfUrl) URL.revokeObjectURL(pdfUrl); }, [pdfUrl]);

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
        {message ? <div style={{ color: '#fca5a5' }}>{message}</div> : <div style={muted}><Loader2 size={14} className="spin" /> Loading...</div>}
      </Shell>
    );
  }

  const locked = LOCKED_STATUSES.includes(lead.status);
  // A recorded touch2_due_at means day 1 went: the doubt is about day 4.
  const day4Doubt = !!lead.touch2_due_at;
  const touchName = day4Doubt ? 'the day 4 follow-up' : 'the day 1 email';
  // A lead with a day 1 on record is never emailed again, so never retried.
  const dayOneOnRecord = !!(lead.touch1_history_id || lead.touch1_message_id);
  const day4Body = lead.body_2 && meta?.followup_attach_pdf === false && meta?.day4_pdf_line
    ? lead.body_2.split('\n\n').filter((p) => p.trim() !== meta.day4_pdf_line).join('\n\n')
    : lead.body_2;
  const archived = !!lead.archived_at;
  const statusLabel = label(meta?.statuses, lead.status);
  const industries = meta?.industries || {};
  const score = lead.score_json || {};
  const criteria = score.criteria || {};

  const saveFields = () => run('save', async () => {
    const changed = Object.fromEntries(Object.entries(fields).filter(([k, v]) => v !== fieldsFrom(lead)[k]));
    const res = await patchLead(lead.id, changed);
    return res.unqueued ? 'Saved. The lead was queued, so it is back to Ready: queue it again.' : 'Saved.';
  });
  const queue = () => run('queue', async () => {
    await queueLead(lead.id);
    return 'Queued: the day 1 and day 4 copy and the PDF are ready below. It goes out only in a batch you start.';
  }, describeSendError);
  const unqueue = () => run('unqueue', async () => { await unqueueLead(lead.id); return 'Back to Ready.'; });
  const archive = () => run('archive', async () => { await archiveLead(lead.id, archiveReason); return 'Archived (kept, never deleted).'; });
  const unarchive = () => run('unarchive', async () => { await unarchiveLead(lead.id); return 'Unarchived.'; });
  const retry = async () => {
    if (!window.confirm('Check every rule again and queue this lead again? Nothing is sent until you start a batch.')) return;
    setBusy('retry');
    setMessage('');
    try {
      await retryLead(lead.id, confirmNotSent);
      setMessage('Queued again. It goes out only in a batch you start.');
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
  const openPdf = () => run('pdf', async () => {
    const url = await pdfBlobUrl(lead.id);
    pdfShaRef.current = lead.pdf_sha256 || '';
    setPdfUrl(url);
    return '';
  });

  const showConfirmBox = lead.status === 'failed' && (needsConfirm || lead.reached_transport);
  const set = (k, v) => setFields((f) => ({ ...f, [k]: v }));

  return (
    <Shell onClose={close} title={`${lead.company || lead.instagram_handle || lead.email || `Lead ${lead.id}`}`}>
      <div style={{ ...muted, display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        <span style={{ color: '#e2e8f0', fontWeight: 600 }}>{statusLabel}</span>
        {lead.instagram_handle && <span>@{lead.instagram_handle}</span>}
        <span>{label(meta?.geographies, lead.geography)}</span>
        <span>source {lead.source}</span>
        {archived && <span style={{ color: '#fbbf24' }}>Archived: {label(meta?.archive_reasons, lead.archived_reason)}</span>}
      </div>
      {lead.last_error && <div style={{ color: '#fbbf24', fontSize: 12 }}>{lead.last_error}</div>}
      {lead.inactive_reason && <div style={muted}>{lead.inactive_reason}</div>}
      {message && <div style={{ color: busy ? '#94a3b8' : '#fde68a', fontSize: 13 }}>{message}</div>}

      {lead.status === 'check_delivery' && (
        <div style={{ ...panel, borderColor: '#f59e0b' }}>
          <h4 style={h4}>Check delivery: {touchName}</h4>
          <div style={{ color: '#fde68a', fontSize: 12 }}>
            It is not certain {touchName} went out. Look at History and the outreach mailbox Sent folder, then record what
            you found. Nothing is sent from here.
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            <button type="button" style={btn('#10b981', !!busy)} disabled={!!busy} onClick={resolveSent}><Check size={13} /> It was sent</button>
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            <input style={{ ...darkInput, width: 140 }} placeholder="Type NOT SENT" value={notSentText}
              onChange={(e) => setNotSentText(e.target.value)} />
            <button type="button" style={btn('#f87171', !!busy || notSentText.trim().toLowerCase() !== 'not sent')}
              disabled={!!busy || notSentText.trim().toLowerCase() !== 'not sent'} onClick={resolveNotSent}>
              <Ban size={13} /> It was not sent
            </button>
          </div>
          <div style={muted}>
            {day4Doubt
              ? 'Not sent only after you checked: it ends the sequence (Inactive). The day 4 follow-up is never sent later and nothing else goes to this person.'
              : 'Not sent only after you checked: the lead then becomes Failed and can be retried, which emails this person.'}
          </div>
        </div>
      )}

      {lead.status === 'failed' && (
        <div style={{ ...panel, borderColor: '#f87171' }}>
          <h4 style={h4}>Failed</h4>
          {dayOneOnRecord && (
            <div style={muted}>Day 1 is on record for this lead, so it is never emailed again: there is no retry.</div>
          )}
          {!dayOneOnRecord && showConfirmBox && (
            <label style={{ display: 'flex', gap: 8, color: '#fde68a', fontSize: 12, alignItems: 'flex-start' }}>
              <input type="checkbox" checked={confirmNotSent} onChange={(e) => setConfirmNotSent(e.target.checked)} />
              This send reached the mail server. I checked History and the outreach mailbox Sent folder: it was not sent.
            </label>
          )}
          {!dayOneOnRecord && (
            <button type="button" style={{ ...btn('#f59e0b', !!busy || (showConfirmBox && !confirmNotSent)), alignSelf: 'flex-start' }}
              disabled={!!busy || (showConfirmBox && !confirmNotSent)} onClick={retry}>
              <RotateCcw size={13} /> Retry (queue again)
            </button>
          )}
        </div>
      )}

      <div style={panel}>
        <h4 style={h4}>Lead</h4>
        <fieldset disabled={locked || !!busy} style={{ border: 'none', padding: 0, margin: 0, display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(200px, 1fr))', gap: 8 }}>
          {TEXT_FIELDS.map(([k, name]) => (
            <label key={k} style={{ ...muted, display: 'flex', flexDirection: 'column', gap: 4 }}>
              {name}
              <input style={darkInput} value={fields[k]} onChange={(e) => set(k, e.target.value)} />
            </label>
          ))}
          <label style={{ ...muted, display: 'flex', flexDirection: 'column', gap: 4 }}>
            Industry
            <select style={darkInput} value={fields.industry} onChange={(e) => set('industry', e.target.value)}>
              {!industries[fields.industry] && <option value={fields.industry}>{fields.industry ? `Not approved: ${fields.industry}` : 'Choose an industry'}</option>}
              {Object.entries(industries).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </label>
          <label style={{ ...muted, display: 'flex', flexDirection: 'column', gap: 4 }}>
            Geography
            <select style={darkInput} value={fields.geography} onChange={(e) => set('geography', e.target.value)}>
              {Object.entries(meta?.geographies || {}).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </label>
          <label style={{ ...muted, display: 'flex', flexDirection: 'column', gap: 4 }}>
            Revenue
            <select style={darkInput} value={fields.revenue_band} onChange={(e) => set('revenue_band', e.target.value)}>
              {Object.entries(meta?.revenue_bands || {}).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </label>
          <label style={{ ...muted, display: 'flex', gap: 8, alignItems: 'center' }}>
            <input type="checkbox" checked={fields.sells_d2c} onChange={(e) => set('sells_d2c', e.target.checked)} /> Sells direct to consumers
          </label>
          <label style={{ ...muted, display: 'flex', gap: 8, alignItems: 'center' }}>
            <input type="checkbox" checked={fields.brand_visible} onChange={(e) => set('brand_visible', e.target.checked)} /> Brand or revenue visible
          </label>
        </fieldset>
        {locked && <div style={muted}>This lead is in its sequence, so its details cannot change now.</div>}
        {!locked && (
          <button type="button" style={{ ...btn('#38bdf8', !fieldsDirty || !!busy), alignSelf: 'flex-start' }} disabled={!fieldsDirty || !!busy} onClick={saveFields}>
            {busy === 'save' ? <Loader2 size={13} className="spin" /> : <Save size={13} />} Save details
          </button>
        )}
      </div>

      <div style={panel}>
        <h4 style={h4}>Score {lead.score ?? 0} of 5 (at least {meta?.min_send_score ?? 4} to send)</h4>
        <ul style={{ margin: 0, paddingLeft: 0, listStyle: 'none', display: 'flex', flexDirection: 'column', gap: 3 }}>
          {CRITERIA.map(([k, name]) => (
            <li key={k} style={{ fontSize: 12, color: criteria[k] ? '#6ee7b7' : '#94a3b8' }}>{criteria[k] ? 'Yes' : 'No'}: {name}</li>
          ))}
        </ul>
        {(score.reasons || []).length > 0 && (
          <ul style={{ margin: 0, paddingLeft: 18, ...muted }}>{score.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
        )}
      </div>

      <div style={panel}>
        <h4 style={h4}>Queue</h4>
        {blockers.length > 0 ? (
          <>
            <div style={muted}>It cannot be queued yet:</div>
            <ul style={{ margin: 0, paddingLeft: 18, color: '#fca5a5', fontSize: 12 }}>{blockers.map((b, i) => <li key={i}>{b}</li>)}</ul>
          </>
        ) : (
          <div style={{ color: '#6ee7b7', fontSize: 12 }}>
            {lead.status === 'queued' ? 'Queued: it goes out in the next batch you start for its geography.' : 'Nothing blocks queueing.'}
          </div>
        )}
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          {['ready', 'needs_research'].includes(lead.status) && !archived && (
            <button type="button" style={btn('#10b981', !!busy || blockers.length > 0)} disabled={!!busy || blockers.length > 0} onClick={queue}
              title="Render the day 1 and day 4 copy and build the client PDF. Sends nothing.">
              {busy === 'queue' ? <Loader2 size={13} className="spin" /> : <ListPlus size={13} />} Queue
            </button>
          )}
          {lead.status === 'queued' && (
            <button type="button" style={btn('#f59e0b', !!busy)} disabled={!!busy} onClick={unqueue}><ListMinus size={13} /> Unqueue</button>
          )}
          {lead.pdf_sha256 && (
            <button type="button" style={btn('#a78bfa', !!busy)} disabled={!!busy} onClick={openPdf}>
              {busy === 'pdf' ? <Loader2 size={13} className="spin" /> : <FileText size={13} />} Load PDF
            </button>
          )}
          {pdfUrl && lead.pdf_sha256 && (
            <>
              <a href={pdfUrl} target="_blank" rel="noreferrer" style={{ ...btn('#a78bfa'), textDecoration: 'none' }}>Open PDF</a>
              <a href={pdfUrl} download={`outreach-lead-${lead.id}-audit.pdf`} style={{ ...btn('#a78bfa'), textDecoration: 'none' }}>Download PDF</a>
            </>
          )}
        </div>
      </div>

      {lead.subject_1 && lead.body_1 ? (
        <CopyPreview title="Day 1 email (as it will be sent)" subject={lead.subject_1} body={lead.body_1} />
      ) : (
        <div style={muted}>Queue the lead to see the day 1 and day 4 emails exactly as they will be sent.</div>
      )}
      {lead.subject_2 && lead.body_2 && (
        <CopyPreview
          title={`Day 4 follow-up (sent only if there is no reply${meta?.followup_attach_pdf === false ? '; the PDF is not attached' : ', with the PDF attached'})`}
          subject={lead.subject_2} body={day4Body} />
      )}
      {lead.touch1_sent_at && (
        <div style={muted}>
          Day 1 sent {fmtTime(lead.touch1_sent_at)}
          {lead.touch2_due_at ? `, follow-up due ${fmtTime(lead.touch2_due_at)}` : ''}
          {lead.touch2_sent_at ? `, follow-up sent ${fmtTime(lead.touch2_sent_at)}` : ''}
        </div>
      )}

      <div style={panel}>
        <h4 style={h4}>Manual audit</h4>
        <OutreachAuditEditor key={lead.id} lead={lead} onDirty={setAuditDirty} onSaved={() => { load(); if (onChanged) onChanged(); }} />
      </div>

      <div style={{ ...panel, flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center' }}>
        {archived ? (
          <button type="button" style={btn('#10b981', !!busy)} disabled={!!busy} onClick={unarchive}><ArchiveRestore size={13} /> Unarchive</button>
        ) : (
          <>
            <select style={darkInput} value={archiveReason} onChange={(e) => setArchiveReason(e.target.value)} disabled={locked}>
              <option value="">Archive as off target: choose a reason</option>
              {Object.entries(meta?.archive_reasons || {}).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
            <button type="button" style={btn('#f87171', !!busy || !archiveReason || locked)} disabled={!!busy || !archiveReason || locked} onClick={archive}>
              <Archive size={13} /> Archive
            </button>
          </>
        )}
      </div>
    </Shell>
  );
}

// The drawer: a modal dialog that takes focus, closes on Escape and gives
// focus back to the row that opened it.
function Shell({ title, onClose, children }) {
  const ref = useDialog(onClose);
  return (
    <div style={{ position: 'fixed', inset: 0, background: 'rgba(2,6,23,0.7)', zIndex: 30, display: 'flex', justifyContent: 'flex-end' }}
      onClick={onClose}>
      <div ref={ref} tabIndex={-1} role="dialog" aria-modal="true" aria-label={title || 'Outreach lead'}
        style={{ width: 'min(720px, 98vw)', background: '#0f172a', borderLeft: '1px solid rgba(255,255,255,0.15)', padding: 20, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 12, color: '#e2e8f0', outline: 'none' }}
        onClick={(e) => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10 }}>
          <h3 style={{ margin: 0, color: '#fff' }}>{title || 'Outreach lead'}</h3>
          <button type="button" style={{ background: 'transparent', border: 'none', color: '#94a3b8', cursor: 'pointer' }} onClick={onClose} title="Close"><X size={18} /></button>
        </div>
        {children}
      </div>
    </div>
  );
}

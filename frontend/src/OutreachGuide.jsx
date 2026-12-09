import { useState, useEffect, useRef } from 'react';
import { Check, Loader2, Save, Send, X, ArrowRight, Circle, ListChecks } from 'lucide-react';
import { input, btn, solidBtn, markTourSeen } from './outreachUi';
import {
  STAGES, TONES, fitLabel, contactLine, statusSentence, cardAction, setupChecklist, sendSummary, FIELD_NAMES,
} from './outreachNext';

// The guided pieces of the Review & send screen: the four-step strip, the
// lead cards, the send card with its setup checklist, inline fixes and the
// first-time tour. Presentation only: every rule, cap and lock stays on the
// server and in OutreachView / OutreachLeadDrawer.

const ink = 'var(--ink, #1b2236)';
const soft = '#4a5370';
const line = 'var(--line, #dfe3ec)';

// ---------------------------------------------------------------- progress strip

// Find, Check, Review emails, Send: how many leads sit in each; a click shows
// only those leads (a second click shows all again).
export function ProgressStrip({ counts, active, onPick, focusKey }) {
  return (
    <nav aria-label="Your four steps" data-tour="strip" style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      <ol style={{ listStyle: 'none', margin: 0, padding: 0, display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 10 }}>
        {STAGES.map((s) => {
          const on = active === s.key;
          const now = focusKey === s.key;
          return (
            <li key={s.key} style={{ display: 'flex' }}>
              <button type="button" aria-pressed={on} onClick={() => onPick(on ? '' : s.key)}
                aria-label={`Step ${s.n}, ${s.label}: ${counts[s.key] || 0} lead${(counts[s.key] || 0) === 1 ? '' : 's'}. ${on ? 'Showing only these. Press to show all.' : 'Press to show only these.'}`}
                style={{
                  flex: 1, textAlign: 'left', cursor: 'pointer', borderRadius: 14, padding: '12px 14px', display: 'flex', flexDirection: 'column', gap: 2,
                  background: on ? ink : '#fff', color: on ? '#fff' : ink,
                  border: `2px solid ${on ? ink : now ? '#b0185a' : line}`,
                }}>
                <span style={{ display: 'flex', alignItems: 'center', gap: 8, fontWeight: 700, fontSize: 14 }}>
                  <span aria-hidden="true" style={{
                    width: 22, height: 22, borderRadius: 999, fontSize: 12, display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
                    background: on ? '#fff' : ink, color: on ? ink : '#fff',
                  }}>{s.n}</span>
                  {s.label}
                  {now && !on && <span style={{ marginLeft: 'auto', fontSize: 11, fontWeight: 700, color: '#9d174d' }}>Do this next</span>}
                </span>
                <span style={{ fontSize: 28, fontWeight: 650, lineHeight: 1.1, fontFamily: 'var(--display, inherit)' }}>{counts[s.key] || 0}</span>
                <span style={{ fontSize: 12.5, color: on ? '#e2e8f0' : soft }}>{s.hint}</span>
              </button>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

// ---------------------------------------------------------------- lead cards

export function LeadCard({ lead, meta, sending, onOpen, selectable, selected, onToggle, disabled, countryName, first }) {
  const step = statusSentence(lead, { sending, geographyLabel: countryName });
  const act = cardAction(lead, { sending, geographyLabel: countryName });
  const tone = TONES[act.tone] || TONES.stop;
  const person = contactLine(lead);
  const fit = fitLabel(lead.score, meta?.min_send_score ?? 4);
  const name = lead.company || lead.email || `Lead ${lead.id}`;
  return (
    <article data-tour={first ? 'card' : undefined} style={{
      background: '#fff', border: `1px solid ${line}`, borderLeft: `5px solid ${tone.border}`, borderRadius: 12, padding: '12px 14px',
      display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap', cursor: 'pointer',
    }} onClick={onOpen}>
      {selectable && (
        <label onClick={(e) => e.stopPropagation()} style={{ display: 'flex', alignItems: 'center' }}>
          <input type="checkbox" checked={!!selected} disabled={disabled} onChange={onToggle}
            aria-label={`Include ${name} in the send`} style={{ width: 20, height: 20 }} />
        </label>
      )}
      <div style={{ flex: '1 1 260px', minWidth: 0, display: 'flex', flexDirection: 'column', gap: 3 }}>
        <div style={{ display: 'flex', gap: 8, alignItems: 'baseline', flexWrap: 'wrap' }}>
          <button type="button" onClick={(e) => { e.stopPropagation(); onOpen(); }} aria-label={`Open ${name}`}
            style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', color: ink, fontWeight: 700, fontSize: 16, textAlign: 'left' }}>
            {name}
          </button>
          {lead.instagram_handle && <span style={{ color: soft, fontSize: 12.5 }}>@{lead.instagram_handle}</span>}
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 7, color: tone.ink, fontWeight: 600, fontSize: 13.5 }}>
          <span aria-hidden="true" style={{ width: 9, height: 9, borderRadius: 999, background: tone.dot, flexShrink: 0 }} />
          {step}
        </div>
        {lead.last_error && <div style={{ color: '#b91c1c', fontSize: 12.5 }}>{lead.last_error}</div>}
        <div style={{ color: soft, fontSize: 13, overflowWrap: 'anywhere' }}>
          <span style={person.has ? undefined : { color: '#9a5b00', fontWeight: 600 }}>{person.has ? `Email: ${person.text}` : person.text}</span>
          {lead.email ? <span> · {lead.email}</span> : <span style={{ color: '#9a5b00' }}> · no email address</span>}
        </div>
      </div>
      <span title={`Score ${lead.score ?? 0} of 5`} style={{
        fontSize: 12.5, fontWeight: 700, borderRadius: 999, padding: '3px 10px',
        background: fit.good ? '#e3f5ec' : '#f1f5f9', color: fit.good ? '#0b5d43' : '#475569',
      }}>{fit.text}</span>
      <button type="button" onClick={(e) => { e.stopPropagation(); onOpen(); }}
        style={{ ...solidBtn(act.tone === 'ready' ? '#0e7a5c' : act.tone === 'warn' ? '#a15c07' : act.tone === 'todo' ? '#4338ca' : '#475569'), padding: '9px 16px', fontSize: 14 }}>
        {act.label} <ArrowRight size={14} />
      </button>
    </article>
  );
}

// ---------------------------------------------------------------- setup checklist

// What is done and what is missing before sending can start, one line each.
export function SetupChecklist({ sending }) {
  const items = setupChecklist(sending);
  if (!items.length) return null;
  const left = items.filter((i) => !i.done).length;
  return (
    <div role="group" aria-label="Sending setup checklist" style={{ background: '#fffbeb', border: '1px solid #f0d9b5', borderRadius: 12, padding: 14, display: 'flex', flexDirection: 'column', gap: 8 }}>
      <b style={{ color: '#6b3d05', fontSize: 15, display: 'flex', alignItems: 'center', gap: 8 }}>
        <ListChecks size={17} /> Sending is paused: {left} step{left === 1 ? '' : 's'} left before email can go out
      </b>
      <ul style={{ listStyle: 'none', margin: 0, padding: 0, display: 'flex', flexDirection: 'column', gap: 8 }}>
        {items.map((i) => (
          <li key={i.key} style={{ display: 'flex', gap: 10, alignItems: 'flex-start' }}>
            <span aria-hidden="true" style={{
              width: 22, height: 22, borderRadius: 999, flexShrink: 0, display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
              background: i.done ? '#0e7a5c' : '#fff', border: `2px solid ${i.done ? '#0e7a5c' : '#c9a46b'}`, color: '#fff',
            }}>{i.done ? <Check size={13} /> : <Circle size={0} />}</span>
            <span style={{ fontSize: 13.5, lineHeight: 1.45, color: '#3b2a10' }}>
              <b>{i.title}</b>{' '}
              <span style={{ fontWeight: 700, color: i.done ? '#0b5d43' : '#9a5b00' }}>{i.done ? '(done)' : i.manual ? '(for you)' : '(missing)'}</span>
              <br />
              {!i.done && <span>{i.how}</span>}
              {!i.done && i.detail && <span style={{ display: 'block', fontSize: 12.5, color: '#6b4a1a' }}>The app says: {i.detail}</span>}
            </span>
          </li>
        ))}
      </ul>
      <div style={{ fontSize: 12.5, color: '#6b4a1a' }}>You can still find leads, audit them and read their emails while sending is paused.</div>
    </div>
  );
}

// ---------------------------------------------------------------- send card

export function SendCard({
  sending, geographies, geography, onGeography, countries, queuedInGeography, batchCount, sendsLeft, withinCap, canSend, starting,
  batchRunning, prepLocked, onSelectAll, onClear, onSend, message, children,
}) {
  const weekly = sending?.weekly;
  const paused = sending ? !!sending.paused : false;
  const country = geographies?.[geography] || '';
  const hold = paused || prepLocked;
  return (
    <section data-tour="send" aria-label="Send the first emails" style={{ background: '#fff', border: `2px solid ${hold ? '#f0d9b5' : '#0e7a5c'}`, borderRadius: 14, padding: 16, display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
        <b style={{ fontSize: 17, color: ink, fontFamily: 'var(--display, inherit)' }}>Send the first emails</b>
        {countries.length > 1 ? (
          <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13.5, color: soft }}>
            Country
            <select style={input} value={geography} onChange={(e) => onGeography(e.target.value)} disabled={batchRunning}>
              <option value="">Choose one country</option>
              {countries.map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </label>
        ) : country ? <span style={{ color: soft, fontSize: 13.5 }}>Country: {country}</span> : null}
      </div>

      {hold && <SetupChecklist sending={sending} />}
      {prepLocked && (
        <div style={{ color: '#6b3d05', fontSize: 13.5 }}>
          The weekly prep job is running, so sending is locked until {sending.prep_lock.until_hhmm_ist || 'it ends'} India time.
        </div>
      )}

      {!geography && <div style={{ color: soft, fontSize: 14 }}>Choose a country first. One send is always one country, because the emails differ per country.</div>}
      {geography === 'other' && <div style={{ color: soft, fontSize: 14 }}>Leads with country Other have no approved email and cannot be sent.</div>}

      {geography && geography !== 'other' && batchCount === 0 && (
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
          <span style={{ color: soft, fontSize: 14 }}>
            {queuedInGeography.length
              ? `${queuedInGeography.length} lead${queuedInGeography.length === 1 ? ' is' : 's are'} ready in ${country}. Read their emails first, then choose who goes.`
              : `No lead is ready to send in ${country} yet.`}
          </span>
          {queuedInGeography.length > 0 && (
            <button type="button" style={btn('#0e7a5c', batchRunning)} disabled={batchRunning} onClick={onSelectAll}>
              Choose all {Math.min(queuedInGeography.length, Math.max(sendsLeft, 0))} ready lead{Math.min(queuedInGeography.length, sendsLeft) === 1 ? '' : 's'}
            </button>
          )}
        </div>
      )}

      {geography && geography !== 'other' && batchCount > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <p style={{ margin: 0, fontSize: 15, lineHeight: 1.5, color: ink }} aria-live="polite">
            {sendSummary({ count: batchCount, country, weeklyRemaining: weekly?.remaining, cap: weekly?.cap, sendsLeft })}
          </p>
          {!withinCap && (
            <div style={{ color: '#b91c1c', fontSize: 13.5 }}>
              Too many chosen: only {sendsLeft} first email{sendsLeft === 1 ? '' : 's'} can go now. Untick some leads.
            </div>
          )}
          <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
            <button type="button" style={{ ...solidBtn('#0e7a5c', !canSend), padding: '13px 22px', fontSize: 16 }} disabled={!canSend} onClick={onSend}>
              {starting ? <Loader2 size={16} className="spin" /> : <Send size={16} />} Send first email to {batchCount} lead{batchCount === 1 ? '' : 's'}
            </button>
            <button type="button" style={btn('#64748b', batchRunning)} disabled={batchRunning} onClick={onClear}>Choose again</button>
          </div>
          {hold && <div style={{ fontSize: 13, color: '#6b3d05' }}>The button works once the setup above is done and sending is resumed.</div>}
        </div>
      )}

      {weekly && (
        <div style={{ fontSize: 12.5, color: weekly.warning ? '#9a4a00' : soft }}>
          This week: {weekly.sent} of {weekly.cap} sent, {weekly.remaining} left.
          {sending?.daily ? ` Last 24 hours: ${sending.daily.sent} of ${sending.daily.limit}, ${sending.daily.remaining} left.` : ''}
          {(sending?.followup_reserve ?? 0) > 0
            ? ` ${sending.followup_reserve} send${sending.followup_reserve === 1 ? ' is' : 's are'} kept back for follow-ups due this week, so ${sendsLeft} can go as first emails.` : ''}
        </div>
      )}
      {message}
      {children}
    </section>
  );
}

// ---------------------------------------------------------------- inline fixes

// The missing thing, shown right where the reason is, with its own Save.
export function InlineFix({ lead, fields, onSave, busy, disabled }) {
  const [vals, setVals] = useState({});
  const list = fields.filter((k) => FIELD_NAMES[k]);
  if (!list.length) return null;
  const changed = Object.fromEntries(Object.entries(vals).filter(([k, v]) => String(v).trim() && String(v).trim() !== String(lead[k] || '')));
  const type = (k) => (k === 'email' ? 'email' : 'text');
  return (
    <form onSubmit={(e) => { e.preventDefault(); if (Object.keys(changed).length) onSave(Object.fromEntries(Object.entries(changed).map(([k, v]) => [k, String(v).trim()]))); }}
      style={{ background: '#fff', border: `1px solid ${line}`, borderRadius: 10, padding: 12, display: 'flex', gap: 10, alignItems: 'flex-end', flexWrap: 'wrap' }}>
      {list.map((k) => (
        <label key={k} style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 13, color: ink, fontWeight: 600, flex: '1 1 200px' }}>
          {FIELD_NAMES[k]}
          <input style={{ ...input, fontSize: 14, padding: '9px 10px' }} type={type(k)} value={vals[k] ?? ''} placeholder={lead[k] ? `Now: ${lead[k]}` : 'Type it here'}
            onChange={(e) => setVals((v) => ({ ...v, [k]: e.target.value }))} disabled={disabled || busy} />
        </label>
      ))}
      <button type="submit" style={{ ...solidBtn('#0e7a5c', disabled || busy || !Object.keys(changed).length), padding: '10px 16px', fontSize: 14 }}
        disabled={disabled || busy || !Object.keys(changed).length}>
        {busy ? <Loader2 size={14} className="spin" /> : <Save size={14} />} Save
      </button>
    </form>
  );
}

// ---------------------------------------------------------------- first-time tour

const TOUR = [
  { target: 'strip', title: 'These four steps are the whole job',
    text: 'Find, Check, Review emails, Send. The big number is how many leads are in each step. Click a step to see only those leads.' },
  { target: 'card', title: 'Each card is one lead',
    text: 'It says in plain words what is happening, who you would email, and how good a fit it is. One button shows the next thing to do.' },
  { target: 'card', title: 'Click a card to open it',
    text: 'The panel shows only the step you are on. Finished steps fold up with a tick, and you can open any of them.' },
  { target: 'send', title: 'Nothing is emailed until you press Send here',
    text: 'You choose who goes, read the sentence on this card and press the green button. Sending stays paused until setup is done.' },
];

// Four small steps, shown once, closable at any time (Escape or Close).
export function Tour({ open, onClose }) {
  const [i, setI] = useState(0);
  const nextRef = useRef(null);
  const step = TOUR[i];
  useEffect(() => { if (open) setI(0); }, [open]);
  useEffect(() => {
    if (!open) return undefined;
    const el = document.querySelector(`[data-tour="${step.target}"]`);
    if (el) {
      el.setAttribute('data-tour-on', '1');
      el.scrollIntoView?.({ block: 'start', behavior: 'smooth' });
    }
    return () => { if (el) el.removeAttribute('data-tour-on'); };
  }, [open, step]);
  useEffect(() => { if (open && nextRef.current) nextRef.current.focus(); }, [open, i]);
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => { if (e.key === 'Escape') { markTourSeen(); onClose(); } };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open, onClose]);
  if (!open) return null;
  const last = i === TOUR.length - 1;
  const finish = () => { markTourSeen(); onClose(); };
  return (
    <>
    <style>{'[data-tour-on] { outline: 3px solid #b0185a; outline-offset: 4px; border-radius: 14px; }'}</style>
    <div role="dialog" aria-modal="false" aria-labelledby="tour-title" style={{
      position: 'fixed', right: 20, bottom: 20, width: 'min(380px, calc(100vw - 32px))', zIndex: 20, background: ink, color: '#fff',
      borderRadius: 14, padding: 16, boxShadow: '0 12px 40px rgba(15,23,42,0.35)', display: 'flex', flexDirection: 'column', gap: 8,
    }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <span style={{ fontSize: 12, fontWeight: 700, letterSpacing: 0.5, textTransform: 'uppercase', color: '#cbd5e1' }}>Tour, {i + 1} of {TOUR.length}</span>
        <button type="button" onClick={finish} aria-label="Close the tour" style={{ marginLeft: 'auto', background: 'transparent', border: 'none', color: '#e2e8f0', cursor: 'pointer', padding: 2 }}><X size={18} /></button>
      </div>
      <b id="tour-title" style={{ fontSize: 17, fontFamily: 'var(--display, inherit)' }}>{step.title}</b>
      <span style={{ fontSize: 14, lineHeight: 1.5, color: '#e2e8f0' }}>{step.text}</span>
      <div style={{ display: 'flex', gap: 8, marginTop: 4 }}>
        {i > 0 && <button type="button" onClick={() => setI(i - 1)} style={{ ...btn('#e2e8f0'), padding: '8px 14px' }}>Back</button>}
        <button ref={nextRef} type="button" onClick={() => (last ? finish() : setI(i + 1))}
          style={{ background: '#fff', color: ink, border: 'none', borderRadius: 8, padding: '8px 16px', fontWeight: 700, cursor: 'pointer', fontSize: 14, marginLeft: 'auto' }}>
          {last ? 'Got it' : 'Next'}
        </button>
      </div>
    </div>
    </>
  );
}

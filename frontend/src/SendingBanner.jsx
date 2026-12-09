import { useState, useEffect, useCallback } from 'react';
import axios from 'axios';
import { AlertTriangle, Pause, Play, Loader2, PlugZap, X } from 'lucide-react';

const API_BASE = '';
const POLL_MS = 30000;

function errorText(err) {
  const d = err?.response?.data?.detail;
  if (d && typeof d === 'object') {
    const problems = Array.isArray(d.problems) && d.problems.length ? ` ${d.problems.join(' ')}` : '';
    return `${d.message || d.code || 'Request failed.'}${problems}`;
  }
  return d || err?.message || 'Request failed.';
}

// Global sending pause (emailer/send_guard.py). Shown on every tab, above <main>.
export default function SendingBanner({ compact = false }) {
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [testing, setTesting] = useState(false);
  const [connection, setConnection] = useState(null);

  // Logs in to the outreach SMTP (or SES) and IMAP mailbox; sends nothing.
  const testConnection = async () => {
    setTesting(true);
    setConnection(null);
    try {
      const res = await axios.post(`${API_BASE}/api/sending/test-connection`);
      setConnection(res.data);
    } catch (err) {
      setConnection({ smtp: `error: ${errorText(err)}`, imap: '' });
    } finally {
      setTesting(false);
    }
  };

  const connectionLine = connection && (
    <div style={{ marginTop: 6, fontSize: 13 }}>
      {connection.provider === 'ses' ? 'SES' : 'SMTP'}: {connection.smtp || 'not tested'}
      {connection.imap ? ` · IMAP: ${connection.imap}` : ''}
    </div>
  );

  const load = useCallback(async () => {
    try {
      const res = await axios.get(`${API_BASE}/api/sending/status`);
      setStatus(res.data);
      setError('');
    } catch (err) {
      setError(errorText(err));
    }
  }, []);

  useEffect(() => {
    load();
    const id = setInterval(load, POLL_MS);
    return () => clearInterval(id);
  }, [load]);

  const setPaused = async (paused) => {
    if (!paused && !window.confirm(
      `Resume sending? Emails will go out from ${status?.outreach?.from_email || 'the outreach address'}.`
    )) return;
    setBusy(true);
    setError('');
    try {
      const res = await axios.post(`${API_BASE}/api/sending/pause`, { paused });
      setStatus(res.data);
    } catch (err) {
      // Refresh first: a successful poll clears the error, which must not
      // wipe the message for the action that just failed.
      await load();
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  // Unknown state (still loading or the status call failed): say so rather
  // than imply sending is running.
  const paused = status ? status.paused : true;
  const blockers = status?.unpause_blockers || [];
  // The weekly prep job's lock (emailer/prep_lock.py): the server refuses
  // resume, the cap and every send (423 prep_running) until it ends.
  const prepLocked = !!status?.prep_lock?.on;

  // Compact (the app shell): one quiet line until the owner opens it. A
  // problem the owner just caused (an error) opens it by itself.
  if (paused && compact && !open && !error) {
    const setupLeft = blockers.length;
    return (
      <div role="status" style={{
        background: '#fdf3e3', borderBottom: '1px solid #f0d9b5', color: '#6b3d05',
        padding: '9px 40px', fontSize: 14, display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap',
      }}>
        <AlertTriangle size={16} style={{ flexShrink: 0 }} />
        <span>
          <strong>Sending is paused.</strong>{' '}
          {setupLeft > 0
            ? `${setupLeft} setup step${setupLeft === 1 ? '' : 's'} left before email can go out. Finding and reviewing leads works now.`
            : prepLocked ? 'The weekly prep job is running.' : 'Ready to resume when you are.'}
          {status?.ai_enabled === false && ' AI is off (not needed for outreach).'}
        </span>
        <button type="button" onClick={() => setOpen(true)} style={{
          marginLeft: 'auto', background: 'transparent', border: '1px solid #c9a46b', color: '#6b3d05',
          borderRadius: 8, padding: '4px 12px', fontSize: 13, cursor: 'pointer',
        }}>
          Show details
        </button>
      </div>
    );
  }

  if (paused) {
    return (
      <div role="status" style={{
        // In the app shell the opened details stay calm amber (not alarm red).
        ...(compact
          ? { background: '#fdf3e3', color: '#6b3d05', borderBottom: '1px solid #f0d9b5', padding: '10px 40px', maxHeight: '38vh', overflowY: 'auto' }
          : { background: '#b91c1c', color: '#fff', padding: '12px 24px' }),
        zIndex: 11,
        display: 'flex', flexWrap: 'wrap', alignItems: 'flex-start', gap: 16, justifyContent: 'space-between',
      }}>
        <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start', flex: '1 1 320px' }}>
          <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: 2 }} />
          <div style={{ fontSize: 14, lineHeight: 1.5 }}>
            <strong>Sending is paused.</strong> Nothing is sent from any tab, the scheduler or follow-ups.
            {!status && <div style={{ opacity: 0.85 }}>Could not read the sending status yet.</div>}
            {blockers.length > 0 && (
              <ul style={{ margin: '6px 0 0', paddingLeft: 18 }}>
                {blockers.map((b, i) => <li key={i}>{b}</li>)}
              </ul>
            )}
            {error && <div style={{ marginTop: 6, fontWeight: 600 }}>{error}</div>}
            {connectionLine}
            <PrepLockNote status={status} />
            <WeeklyCounter weekly={status?.weekly} onSaved={setStatus} locked={prepLocked} light={compact} />
            {!compact && <AiOffNote status={status} />}
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <BannerButton
            label="Test connection" icon={PlugZap} busy={testing} onClick={testConnection}
            disabled={testing || !status?.outreach?.from_email} onLight={compact}
          />
          <BannerButton
            label="Resume sending" icon={Play} busy={busy} onClick={() => setPaused(false)}
            disabled={busy || !status || blockers.length > 0 || prepLocked} onLight={compact}
          />
          <BannerButton label="Pause now" icon={Pause} busy={busy} onClick={() => setPaused(true)} disabled={busy} onLight={compact} />
          {compact && (
            <BannerButton label="Hide details" icon={X} busy={false} onClick={() => { setOpen(false); setError(''); }} disabled={false} onLight />
          )}
        </div>
      </div>
    );
  }

  return (
    <div role="status" style={{
      // Dark green on the pale green bar: readable (WCAG AA) on the light page.
      background: 'rgba(16, 185, 129, 0.15)', borderBottom: '1px solid rgba(16, 185, 129, 0.4)',
      color: '#065f46', padding: '6px 24px', fontSize: 13, zIndex: 11,
      display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 12, justifyContent: 'space-between',
    }}>
      <div>
        Sending is on, from <strong>{status.outreach?.from_email || 'the configured sender'}</strong>.
        {error && <span style={{ marginLeft: 8, color: '#b91c1c' }}>{error}</span>}
        {connectionLine}
        <PrepLockNote status={status} />
        <WeeklyCounter weekly={status?.weekly} onSaved={setStatus} locked={prepLocked} />
        <AiOffNote status={status} />
      </div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        <BannerButton label="Test connection" icon={PlugZap} busy={testing} onClick={testConnection} disabled={testing} onLight />
        <BannerButton label="Pause now" icon={Pause} busy={busy} onClick={() => setPaused(true)} disabled={busy} onLight />
      </div>
    </div>
  );
}

// While the weekly prep job runs, the server locks sending controls (pausing
// still works) until the lock is cleared or expires.
function PrepLockNote({ status }) {
  const lock = status?.prep_lock;
  if (!lock?.on) return null;
  return (
    <div style={{ marginTop: 6, fontSize: 13, fontWeight: 600 }}>
      Weekly prep running, sending controls locked until {lock.until_hhmm_ist || 'it ends'} IST.
      <span style={{ fontWeight: 400 }}> Pausing still works.</span>
    </div>
  );
}

// Global AI switch (AI_CALLS_ENABLED, off by default): AI audits, AI drafts
// and AI copy answer "AI is off"; the Outreach tab needs no AI.
function AiOffNote({ status }) {
  // Unknown (no status yet) shows nothing rather than guess.
  if (status?.ai_enabled !== false) return null;
  return (
    <div style={{ marginTop: 6, fontSize: 13 }}>
      <span style={{
        display: 'inline-block', padding: '2px 10px', borderRadius: 999, fontWeight: 600,
        background: 'rgba(100, 116, 139, 0.25)',
      }}>
        AI is off
      </span>
      {' '}AI audits and AI drafting are disabled (AI_CALLS_ENABLED=false). Outreach works without AI.
    </div>
  );
}

const CAP_MIN = 1;
const CAP_MAX = 500;
const DELIVERABILITY_NOTE = 'A new domain should start slow: about 5 to 10 a day for the first 2 weeks, then 30 to 50 a day per mailbox. Going much higher from one mailbox sends more mail to spam.';

// "N of CAP sent this week" (Monday 00:00 IST reset), amber from the warning
// threshold, and the owner's control to change the cap.
function WeeklyCounter({ weekly, onSaved, locked = false, light = false }) {
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState('');
  const [saving, setSaving] = useState(false);
  const [capError, setCapError] = useState('');

  if (!weekly) return null;

  const startEdit = () => {
    setValue(String(weekly.cap));
    setCapError('');
    setEditing(true);
  };

  const save = async () => {
    const cap = Number(value);
    if (!Number.isInteger(cap) || cap < CAP_MIN || cap > CAP_MAX) {
      setCapError(`Enter a whole number from ${CAP_MIN} to ${CAP_MAX}.`);
      return;
    }
    setSaving(true);
    setCapError('');
    try {
      const res = await axios.post(`${API_BASE}/api/sending/weekly-cap`, { cap });
      onSaved(res.data);
      setEditing(false);
    } catch (err) {
      setCapError(errorText(err));
    } finally {
      setSaving(false);
    }
  };

  const amber = weekly.warning || weekly.blocked;
  const pill = {
    display: 'inline-block', padding: '2px 10px', borderRadius: 999, fontWeight: 600,
    background: amber ? '#f59e0b' : (light ? 'rgba(107,61,5,0.12)' : 'rgba(255,255,255,0.14)'),
    color: amber ? '#1c1917' : 'inherit',
  };

  return (
    <div style={{ marginTop: 6, fontSize: 13, display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }}>
      <span style={pill} title={`Warning from ${weekly.warn_at}. Resets Monday 00:00 India time. ${DELIVERABILITY_NOTE}`}>
        {weekly.sent} of {weekly.cap} sent this week
      </span>
      {weekly.blocked && <span>Weekly cap reached; resets Monday 00:00 India time.</span>}
      {!weekly.blocked && weekly.warning && <span>Close to the weekly cap.</span>}
      {!editing && !locked && (
        <button type="button" onClick={startEdit} style={linkButton}>Change cap</button>
      )}
      {editing && (
        <div style={{ flexBasis: '100%', display: 'flex', flexDirection: 'column', gap: 6 }}>
          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }}>
            <label htmlFor="weekly-cap-input">Weekly cap</label>
            <input
              id="weekly-cap-input" type="number" min={CAP_MIN} max={CAP_MAX} step={1}
              value={value} onChange={(e) => setValue(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') save(); if (e.key === 'Escape') setEditing(false); }}
              style={{
                width: 80, padding: '4px 8px', borderRadius: 6, border: '1px solid rgba(255,255,255,0.35)',
                background: 'rgba(0,0,0,0.25)', color: 'inherit', fontSize: 13,
              }}
            />
            <button type="button" onClick={save} disabled={saving} style={linkButton}>
              {saving ? 'Saving…' : 'Save'}
            </button>
            <button type="button" onClick={() => setEditing(false)} disabled={saving} style={linkButton}>
              Cancel
            </button>
          </div>
          <div style={{ opacity: 0.9, maxWidth: 640 }}>{DELIVERABILITY_NOTE}</div>
          {capError && <div style={{ fontWeight: 600 }}>{capError}</div>}
        </div>
      )}
    </div>
  );
}

const linkButton = {
  padding: '2px 10px', borderRadius: 6, border: '1px solid rgba(255,255,255,0.35)',
  background: 'rgba(255,255,255,0.12)', color: 'inherit', fontSize: 12, fontWeight: 600, cursor: 'pointer',
};

// onLight: the button sits on the pale green "sending is on" bar, so it
// uses dark green text instead of white.
function BannerButton({ label, icon: Icon, busy, onClick, disabled, onLight = false }) {
  const fg = onLight ? '#065f46' : '#fff';
  return (
    <button
      type="button" onClick={onClick} disabled={disabled}
      style={{
        display: 'inline-flex', alignItems: 'center', gap: 6, padding: '6px 14px',
        borderRadius: 8, border: onLight ? '1px solid rgba(6, 95, 70, 0.45)' : '1px solid rgba(255,255,255,0.35)',
        background: onLight ? (disabled ? 'rgba(255,255,255,0.4)' : 'rgba(255,255,255,0.75)')
          : (disabled ? 'rgba(255,255,255,0.08)' : 'rgba(255,255,255,0.18)'),
        color: fg, opacity: disabled ? 0.55 : 1, fontSize: 13, fontWeight: 600,
        cursor: disabled ? 'not-allowed' : 'pointer', whiteSpace: 'nowrap',
      }}
    >
      {busy ? <Loader2 size={14} className="spin" /> : <Icon size={14} />}
      {label}
    </button>
  );
}

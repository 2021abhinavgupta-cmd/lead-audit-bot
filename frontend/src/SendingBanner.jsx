import { useState, useEffect, useCallback } from 'react';
import axios from 'axios';
import { AlertTriangle, Pause, Play, Loader2, PlugZap } from 'lucide-react';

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
export default function SendingBanner() {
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

  if (paused) {
    return (
      <div role="status" style={{
        background: '#b91c1c', color: '#fff', padding: '12px 24px', zIndex: 11,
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
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <BannerButton
            label="Test connection" icon={PlugZap} busy={testing} onClick={testConnection}
            disabled={testing || !status?.outreach?.from_email}
          />
          <BannerButton
            label="Resume sending" icon={Play} busy={busy} onClick={() => setPaused(false)}
            disabled={busy || !status || blockers.length > 0}
          />
          <BannerButton label="Pause now" icon={Pause} busy={busy} onClick={() => setPaused(true)} disabled={busy} />
        </div>
      </div>
    );
  }

  return (
    <div role="status" style={{
      background: 'rgba(16, 185, 129, 0.15)', borderBottom: '1px solid rgba(16, 185, 129, 0.4)',
      color: '#d1fae5', padding: '6px 24px', fontSize: 13, zIndex: 11,
      display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 12, justifyContent: 'space-between',
    }}>
      <span>
        Sending is on, from <strong>{status.outreach?.from_email || 'the configured sender'}</strong>.
        {error && <span style={{ marginLeft: 8, color: '#fecaca' }}>{error}</span>}
        {connectionLine}
      </span>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        <BannerButton label="Test connection" icon={PlugZap} busy={testing} onClick={testConnection} disabled={testing} />
        <BannerButton label="Pause now" icon={Pause} busy={busy} onClick={() => setPaused(true)} disabled={busy} />
      </div>
    </div>
  );
}

function BannerButton({ label, icon: Icon, busy, onClick, disabled }) {
  return (
    <button
      type="button" onClick={onClick} disabled={disabled}
      style={{
        display: 'inline-flex', alignItems: 'center', gap: 6, padding: '6px 14px',
        borderRadius: 8, border: '1px solid rgba(255,255,255,0.35)',
        background: disabled ? 'rgba(255,255,255,0.08)' : 'rgba(255,255,255,0.18)',
        color: disabled ? 'rgba(255,255,255,0.5)' : '#fff', fontSize: 13, fontWeight: 600,
        cursor: disabled ? 'not-allowed' : 'pointer', whiteSpace: 'nowrap',
      }}
    >
      {busy ? <Loader2 size={14} className="spin" /> : <Icon size={14} />}
      {label}
    </button>
  );
}

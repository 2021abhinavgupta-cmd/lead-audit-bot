import { useState, useEffect, useCallback, useRef } from 'react';
import { Loader2, Bot, Square, CircleCheck, CircleAlert } from 'lucide-react';
import { liveAuditStatus, startLiveAudit, liveAuditFeed, stopLiveAudit, openInstagramLogin } from './outreachApi';
import { errText, errDetail } from './apiErrors';
import { btn, solidBtn, LOCKED_STATUSES } from './outreachUi';

// "Audit with Claude": one live Claude Code audit of this lead on the computer
// that runs the app, in a browser window the owner can watch. This panel
// starts it, shows a live "Now doing" feed (every 2 seconds), a Stop button
// and the result. It never sends: the
// run can only read leads and save the audit (outreach/live_audit.py).

const ink = 'var(--ink, #1b2236)';
const soft = 'var(--ink-soft, #4a5370)';
const line = 'var(--line, #dfe3ec)';
const POLL_MS = 2000;

const STEP_NAMES = {
  start: 'Starting', website: 'Website', pages: 'Website pages', instagram: 'Instagram', numbers: 'Numbers',
  contact: 'Finding the contact', screenshot: 'Screenshot', audit: 'Writing the audit', upload: 'Saving', done: 'Done', error: 'Stopped', stopped: 'Stopped',
};

const MODEL_NAMES = { sonnet: 'Claude Sonnet', opus: 'Claude Opus', haiku: 'Claude Haiku', 'claude-sonnet-5-5': 'Claude Sonnet 5.5', 'claude-opus-5-5': 'Claude Opus 5.5', 'claude-haiku-5-5': 'Claude Haiku 5.5' };
const modelName = (m) => (MODEL_NAMES[String(m || '').toLowerCase()] ? `${MODEL_NAMES[String(m).toLowerCase()]} (${m})` : (m || 'Claude'));

function tokensText(n) {
  return n >= 1e6 ? `${(n / 1e6).toFixed(1)} million` : `${Math.round(n / 1000)}k`;
}

// Anthropic does not tell other programs how much of the 5 hour limit is left,
// so the app shows what an audit really used, measured from your own runs.
function usageText(u) {
  if (!u || !u.typical_tokens) {
    return 'Not measured yet. One audit takes a lot of work (dozens of page views), so expect it to use a noticeable part of your 5 hour limit. After the first audit finishes, this shows the real amount. To see what is left, type /usage in Claude Code.';
  }
  return `One audit used about ${tokensText(u.typical_tokens)} tokens (the middle of your last ${u.runs} audit${u.runs === 1 ? '' : 's'}). The app cannot read how much of the 5 hour limit is left: type /usage in Claude Code to see it. If the limit runs out, the audit stops and says when it resets.`;
}

function timeText(value) {
  if (!value) return '';
  const when = new Date(`${String(value).replace(' ', 'T')}Z`);
  if (Number.isNaN(when.getTime())) return '';
  return when.toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

export default function LiveAuditPanel({ lead, onFinished, onRunningChange }) {
  const [status, setStatus] = useState(null);
  const [feed, setFeed] = useState({ run: null, progress: [] });
  const [busy, setBusy] = useState('');
  const [message, setMessage] = useState('');
  const wasRunning = useRef(false);
  const leadId = lead.id;

  const loadStatus = useCallback(() => liveAuditStatus().then(setStatus).catch(() => setStatus(null)), []);
  const loadFeed = useCallback(() => liveAuditFeed(leadId).then((d) => { setFeed(d); return d; }).catch(() => null), [leadId]);

  useEffect(() => { loadStatus(); loadFeed(); }, [loadStatus, loadFeed]);

  const run = feed.run;
  const running = run?.state === 'running' || run?.state === 'starting';
  useEffect(() => { if (onRunningChange) onRunningChange(running); }, [running, onRunningChange]);

  // Every 2 seconds while this lead's audit runs; stops on unmount.
  useEffect(() => {
    if (!running) return undefined;
    const t = setInterval(() => { loadFeed(); }, POLL_MS);
    return () => clearInterval(t);
  }, [running, loadFeed]);
  useEffect(() => {
    if (running) { wasRunning.current = true; return; }
    if (wasRunning.current) {
      wasRunning.current = false;
      loadStatus();
      if (onFinished) onFinished();
    }
  }, [running, loadStatus, onFinished]);

  const otherRun = status?.run && status.run.state === 'running' && status.run.lead_id !== leadId ? status.run : null;
  // Why the button cannot be pressed, in plain words ('' = it can).
  let why = '';
  if (!status) why = 'Checking whether Claude can run on this computer...';
  else if (status.problems?.length) why = status.problems[0].message;
  else if (lead.archived_at) why = 'This lead is archived.';
  else if (LOCKED_STATUSES.includes(lead.status) || !['ready', 'needs_research', 'queued', 'failed'].includes(lead.status)) {
    why = 'This lead is already being emailed (or finished), so it is not audited again.';
  } else if (!lead.instagram_handle && !lead.website && !lead.company) why = 'Add the company name, website or Instagram handle first (Edit details).';
  else if (otherRun) why = `Claude is auditing ${otherRun.company || `lead ${otherRun.lead_id}`} right now. One audit at a time.`;
  else if (status.prep_lock?.on && !running) why = 'The weekly prep job is running. Wait until it has finished.';

  const start = async () => {
    const redo = lead.status === 'queued'
      ? '\n\nThe emails for this lead are already made; a new audit puts it back to draft.' : '';
    if (!window.confirm(`Start Claude on this computer to audit ${lead.company || 'this lead'}?\n\nA browser window opens and you can watch it visit the website and the public Instagram. It saves the audit and screenshots, then stops. It never sends.${redo}`)) return;
    setBusy('start');
    setMessage('');
    try {
      await startLiveAudit(leadId);
      await loadFeed();
      loadStatus();
    } catch (err) {
      const d = errDetail(err);
      setMessage(d && typeof d === 'object' && d.message ? d.message : errText(err));
      loadStatus();
    } finally {
      setBusy('');
    }
  };
  const signIn = async () => {
    setBusy('signin');
    setMessage('');
    try {
      await openInstagramLogin();
      setMessage('A Chrome window opened on Instagram. Sign in with your spare account there, then close that window. The audit browser remembers it.');
    } catch (err) {
      const d = errDetail(err);
      setMessage(d && typeof d === 'object' && d.message ? d.message : errText(err));
    } finally {
      setBusy('');
    }
  };
  const stop = async () => {
    if (!window.confirm('Stop Claude now? Anything it has not saved yet is lost.')) return;
    setBusy('stop');
    try {
      await stopLiveAudit();
      await loadFeed();
    } catch (err) {
      setMessage(errText(err));
    } finally {
      setBusy('');
    }
  };

  const progress = feed.progress || [];
  const latest = progress[progress.length - 1];
  const browserText = status?.browser === 'chrome'
    ? 'It uses your own Chrome (the Claude extension must be connected), so you see the cursor. Your signed in sites are visible to it; it is told to use public pages only.'
    : 'A new browser window opens on the computer that runs the app (signed out of everything).';

  return (
    <div style={{ background: '#fff', border: `1.5px solid ${running ? '#6366f1' : line}`, borderRadius: 12, padding: 14, display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
        <Bot size={18} color={ink} />
        <b style={{ color: ink, fontSize: 14 }}>Audit with Claude</b>
        <span style={{ color: soft, fontSize: 12.5 }}>watch it look at the website and Instagram, live</span>
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 8 }}>
          {running ? (
            <button type="button" style={btn('#b91c1c', busy === 'stop')} disabled={busy === 'stop'} onClick={stop}>
              {busy === 'stop' ? <Loader2 size={13} className="spin" /> : <Square size={13} />} Stop
            </button>
          ) : (
            <button type="button" style={solidBtn('#4f46e5', !!why || !!busy)} disabled={!!why || !!busy} onClick={start}
              title={why || 'Start a live audit of this lead'}>
              {busy === 'start' ? <Loader2 size={14} className="spin" /> : <Bot size={14} />} Audit with Claude
            </button>
          )}
        </span>
      </div>
      {!running && why && <div style={{ color: soft, fontSize: 12.5, lineHeight: 1.5 }}>Not available: {why}</div>}
      {status && (
        <div style={{ background: '#f1f5f9', borderRadius: 10, padding: '8px 12px', fontSize: 13, lineHeight: 1.55, color: '#1e293b' }}>
          <div>
            <b>Uses Claude account:</b> {status.account?.logged_in ? `${status.account.email}${status.account.plan ? ` (${status.account.plan} plan)` : ''}` : 'not signed in (run "claude login" on this computer)'}
          </div>
          <div><b>Model:</b> {modelName(status.model)}, {status.effort || 'medium'} effort</div>
          <div>
            <b>Usage:</b> {usageText(status.usage)}
          </div>
        </div>
      )}
      {status && !running && (
        <div style={{ fontSize: 13, lineHeight: 1.5, color: '#1e293b', display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
          <button type="button" style={btn('#475569', !!busy)} disabled={!!busy} onClick={signIn}>Sign in to Instagram (once)</button>
          <span>{status.instagram_login_saved
            ? 'A saved Instagram sign in is in the audit browser.'
            : 'Instagram hides post dates and likes from signed out visitors, so audits can stop at a login wall. Sign in once with a spare account (not your main one); your password is typed only into Chrome.'}</span>
        </div>
      )}
      {!running && !why && <div style={{ color: soft, fontSize: 12.5, lineHeight: 1.5 }}>{browserText} It never sends anything.</div>}
      {message && <div style={{ color: '#b91c1c', fontSize: 13 }}>{message}</div>}

      {running && (
        <div style={{ background: '#eef2ff', borderRadius: 10, padding: '10px 12px', display: 'flex', gap: 10, alignItems: 'flex-start' }}>
          <Loader2 size={16} className="spin" color="#4338ca" style={{ marginTop: 2, flexShrink: 0 }} />
          <div>
            <div style={{ fontSize: 11.5, fontWeight: 700, letterSpacing: 0.5, textTransform: 'uppercase', color: '#4338ca' }}>Now doing</div>
            <div style={{ color: ink, fontSize: 14, lineHeight: 1.45 }}>{latest ? latest.text : 'Starting Claude...'}</div>
          </div>
        </div>
      )}
      {run && !running && run.result && (
        <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start', fontSize: 13.5, color: run.state === 'done' ? '#065f46' : '#92400e',
          background: run.state === 'done' ? '#ecfdf5' : '#fffbeb', borderRadius: 10, padding: '10px 12px' }}>
          {run.state === 'done' ? <CircleCheck size={16} style={{ flexShrink: 0, marginTop: 1 }} /> : <CircleAlert size={16} style={{ flexShrink: 0, marginTop: 1 }} />}
          <span>{run.result}</span>
        </div>
      )}
      {progress.length > 1 && (
        <details open={running}>
          <summary style={{ cursor: 'pointer', color: ink, fontSize: 13, fontWeight: 600 }}>Everything it did ({progress.length} steps)</summary>
          <ol style={{ margin: '8px 0 0', padding: 0, listStyle: 'none', display: 'flex', flexDirection: 'column', gap: 4, maxHeight: 220, overflowY: 'auto' }}>
            {progress.map((p, i) => (
              <li key={i} style={{ display: 'grid', gridTemplateColumns: '92px 110px 1fr', gap: 8, fontSize: 12.5, whiteSpace: 'normal', color: ink }}>
                <span style={{ color: soft, whiteSpace: 'nowrap' }}>{timeText(p.time)}</span>
                <span style={{ color: soft }}>{STEP_NAMES[p.step] || p.step}</span>
                <span>{p.text}{p.shot ? <span style={{ color: soft }}> (screenshot {p.shot})</span> : null}</span>
              </li>
            ))}
          </ol>
        </details>
      )}
    </div>
  );
}

import { useState, useEffect, useCallback, useRef } from 'react';
import { Loader2, RefreshCw } from 'lucide-react';
import { listReplies, tagReply, markRepliesSeen, weeklyAnalytics } from './outreachApi';
import { errText } from './apiErrors';
import { card, btn, input, errorBox, okBox, fmtTime } from './outreachUi';

// Must match storage.db.REPLY_TAGS (test_tag_options_match_backend_tags).
const TAG_OPTIONS = [
  { value: 'hot', label: 'Hot' },
  { value: 'follow_up', label: 'Follow-up' },
  { value: 'not_now', label: 'Not Now' },
  { value: 'unsubscribe', label: 'Unsubscribe' },
  { value: 'meeting_booked', label: 'Meeting booked' },
];

const FILTERS = [
  { key: 'all', label: 'All' },
  { key: 'unread', label: 'Unread' },
  { key: 'untagged', label: 'Untagged' },
  ...TAG_OPTIONS.map((t) => ({ key: t.value, label: t.label })),
];
const PAGE = 50;
const SENTIMENT_COLOR = { positive: '#059669', negative: '#dc2626', neutral: '#64748b' };

const UNSUBSCRIBE_WARNING = 'Tagging this reply Unsubscribe stops all email to this person and anyone who shared the address line, '
  + 'and removes them from outreach. Removing the tag later does not subscribe them back: an opt out is only undone by hand.\n\nTag as Unsubscribe?';

export default function RepliesPanel({ onUnreadChange }) {
  const [filter, setFilter] = useState('all');
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busyId, setBusyId] = useState('');
  const [loading, setLoading] = useState(false);
  const seq = useRef(0);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);

  const load = useCallback((f, offset) => {
    const mine = ++seq.current;
    setLoading(true);
    return listReplies({ filter: f, limit: PAGE, offset })
      .then((d) => {
        if (!mounted.current || mine !== seq.current) return;
        // Tagging or marking seen can empty the last page of a filter: go back to the last page that has rows.
        if (d.total > 0 && offset >= d.total) {
          setOffset(Math.max(0, (Math.ceil(d.total / PAGE) - 1) * PAGE));
          return;
        }
        if (d.total === 0 && offset > 0) { setOffset(0); return; }
        setData(d); setError('');
        if (onUnreadChange) onUnreadChange(d.unread || 0);
      })
      .catch((err) => { if (mounted.current && mine === seq.current) setError(errText(err)); })
      .finally(() => { if (mounted.current && mine === seq.current) setLoading(false); });
  }, [onUnreadChange]);

  useEffect(() => { load(filter, offset); }, [load, filter, offset]);

  const chooseFilter = (key) => { setFilter(key); setOffset(0); setNotice(''); };

  const changeTag = async (reply, tag) => {
    if (tag === reply.tag) return;
    if (tag === 'unsubscribe' && !window.confirm(UNSUBSCRIBE_WARNING)) return;
    setBusyId(reply.id); setError(''); setNotice('');
    try {
      const r = await tagReply(reply.id, tag);
      if (tag === 'unsubscribe') {
        const n = (r.suppressed || []).length;
        setNotice(`Unsubscribed: ${n} address${n === 1 ? '' : 'es'} will not be emailed again.`);
      }
      await load(filter, offset);
    } catch (err) {
      if (mounted.current) setError(errText(err));
    } finally {
      if (mounted.current) setBusyId('');
    }
  };

  const markSeen = async (ids) => {
    if (!ids.length) return;
    setBusyId(ids.length === 1 ? ids[0] : '*'); setError('');
    try {
      await markRepliesSeen(ids);
      await load(filter, offset);
    } catch (err) {
      if (mounted.current) setError(errText(err));
    } finally {
      if (mounted.current) setBusyId('');
    }
  };

  const replies = data?.replies || [];
  const total = data?.total || 0;
  const unreadOnPage = replies.filter((r) => r.unread).map((r) => r.id);
  const from = total ? offset + 1 : 0;
  const to = Math.min(offset + PAGE, total);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }} role="group" aria-label="Filter replies">
        {FILTERS.map((f) => (
          <button key={f.key} type="button" aria-pressed={filter === f.key} onClick={() => chooseFilter(f.key)}
            style={{ ...btn('#2563eb'), ...(filter === f.key ? { background: '#2563eb', color: '#fff' } : {}) }}>
            {f.label}{f.key === 'unread' && data ? ` (${data.unread || 0})` : ''}
          </button>
        ))}
        <button type="button" style={btn('#64748b', loading)} disabled={loading} onClick={() => load(filter, offset)}>
          {loading ? <Loader2 size={13} className="spin" /> : <RefreshCw size={13} />} Refresh
        </button>
        <button type="button" style={btn('#059669', !unreadOnPage.length || busyId === '*')} disabled={!unreadOnPage.length || busyId === '*'}
          onClick={() => markSeen(unreadOnPage)}>Mark page seen</button>
      </div>

      {error && <div style={errorBox}>{error}</div>}
      {notice && <div style={okBox}>{notice}</div>}

      {data && !replies.length && !loading && (
        <div style={{ ...card, color: '#64748b' }}>No replies here yet. Auto replies and bounces never show in this list.</div>
      )}

      {replies.map((r) => (
        <div key={r.id} style={{ ...card, display: 'flex', flexDirection: 'column', gap: 6, borderLeft: r.unread ? '4px solid #2563eb' : undefined }}>
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'baseline' }}>
            <b style={{ fontSize: 14 }}>{r.from_name || r.from_email}</b>
            {r.from_name && <span style={{ fontSize: 12, color: '#64748b' }}>{r.from_email}</span>}
            {r.company && <span style={{ fontSize: 12 }}>at {r.company}</span>}
            {r.unread && <span style={{ fontSize: 11, color: '#2563eb', fontWeight: 700 }}>NEW</span>}
            <span style={{ marginLeft: 'auto', fontSize: 12, color: '#64748b' }}>{fmtTime(r.timestamp)}</span>
          </div>
          {r.subject && <div style={{ fontSize: 12, color: '#64748b' }}>{r.subject}</div>}
          {/* Untrusted email text: a plain text node only, never HTML. */}
          <div style={{ fontSize: 13, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{r.snippet}</div>
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
            {r.sentiment && (
              <span style={{ fontSize: 12, color: SENTIMENT_COLOR[r.sentiment] || '#64748b' }} title="A rough automatic hint from the wording">
                Sounds {r.sentiment}
              </span>
            )}
            <label style={{ fontSize: 12, display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              Tag
              <select style={input} value={r.tag || ''} disabled={busyId === r.id} aria-label={`Tag for ${r.from_name || r.from_email}`}
                onChange={(e) => changeTag(r, e.target.value)}>
                <option value="">No tag</option>
                {TAG_OPTIONS.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
              </select>
            </label>
            {r.unread && (
              <button type="button" style={btn('#059669', busyId === r.id)} disabled={busyId === r.id} onClick={() => markSeen([r.id])}>
                Mark seen
              </button>
            )}
          </div>
        </div>
      ))}

      {(offset > 0 || total > PAGE) && (
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 13 }}>
          <button type="button" style={btn('#2563eb', offset === 0 || loading)} disabled={offset === 0 || loading}
            onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</button>
          <span>{from} to {to} of {total}</span>
          <button type="button" style={btn('#2563eb', to >= total || loading)} disabled={to >= total || loading}
            onClick={() => setOffset(offset + PAGE)}>Next</button>
        </div>
      )}
    </div>
  );
}

const pct = (v) => (v == null ? '' : `${(v * 100).toFixed(1)}%`);
const cell = { padding: '6px 8px', textAlign: 'right' };
const head = { ...cell, fontSize: 12, color: '#64748b', borderBottom: '1px solid rgba(148,163,184,0.4)' };

export function AnalyticsTable() {
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const load = useCallback(() => {
    setLoading(true);
    return weeklyAnalytics(12).then((d) => { setData(d); setError(''); })
      .catch((err) => setError(errText(err)))
      .finally(() => setLoading(false));
  }, []);
  useEffect(() => { load(); }, [load]);

  const weeks = data?.weeks || [];
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <p style={{ margin: 0, fontSize: 13, color: '#64748b' }}>
        Each row is a sending week (Monday to Sunday, India time) of day 1 emails. Replies count the leads that replied at any time.
        Scale up only after a reply rate above 10%. Open rates are directional only.
      </p>
      <div>
        <button type="button" style={btn('#64748b', loading)} disabled={loading} onClick={load}>
          {loading ? <Loader2 size={13} className="spin" /> : <RefreshCw size={13} />} Refresh
        </button>
      </div>
      {error && <div style={errorBox}>{error}</div>}
      {data && data.open_tracking === false && (
        <div style={{ fontSize: 12, color: '#92400e' }}>Open tracking is off, so new sends will show open rate as not tracked.</div>
      )}
      <div style={{ overflowX: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
          <thead>
            <tr>
              <th style={{ ...head, textAlign: 'left' }}>Week</th>
              <th style={head}>Sent</th>
              <th style={head}>Open rate</th>
              <th style={head}>Replies</th>
              <th style={head}>Positive replies</th>
              <th style={head}>Meetings booked</th>
              <th style={head}>Reply rate</th>
            </tr>
          </thead>
          <tbody>
            {weeks.map((w) => {
              const above = w.reply_rate != null && w.reply_rate > 0.1;
              return (
                <tr key={w.week_start_ist} style={{ borderBottom: '1px solid rgba(148,163,184,0.2)' }}>
                  <td style={{ ...cell, textAlign: 'left' }}>{w.week_start_ist}</td>
                  <td style={cell}>{w.sent}</td>
                  <td style={cell}>
                    {w.open_rate == null
                      ? <span style={{ color: '#64748b' }}>not tracked</span>
                      : <span title={`${w.opened} opened of ${w.tracked_sends} tracked sends`}>{pct(w.open_rate)}</span>}
                  </td>
                  <td style={cell}>{w.replies}</td>
                  <td style={cell}>
                    {w.positive_replies}
                    {w.positive_reply_rate != null && <span style={{ color: '#64748b' }}> ({pct(w.positive_reply_rate)})</span>}
                  </td>
                  <td style={cell}>{w.meetings_booked}</td>
                  <td style={cell}>
                    {w.reply_rate == null ? <span style={{ color: '#64748b' }}>n/a</span> : pct(w.reply_rate)}
                    {above && <span style={{ color: '#059669', fontWeight: 700 }}> above 10%</span>}
                  </td>
                </tr>
              );
            })}
            {data && !weeks.length && <tr><td colSpan={7} style={{ ...cell, textAlign: 'left', color: '#64748b' }}>No sends yet.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}

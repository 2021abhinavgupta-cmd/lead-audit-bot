import { useState, useEffect, useCallback, useRef } from 'react';
import { Loader2, RefreshCw } from 'lucide-react';
import { listSent } from './outreachApi';
import { errText } from './apiErrors';
import { card, btn, errorBox, fmtTime } from './outreachUi';

const FILTERS = [
  { key: 'all', label: 'All sent' },
  { key: 'awaiting', label: 'Waiting for follow-up' },
  { key: 'followup_sent', label: 'Follow-up sent' },
  { key: 'replied', label: 'Replied' },
];
const PAGE = 50;

// One word for where this person is in the two-email sequence.
export function sentStage(row) {
  if (row.replied_at) return { text: 'Replied', color: '#059669' };
  if (row.touch2_sent_at) return { text: 'Follow-up sent', color: '#2563eb' };
  if (row.status === 'inactive' || row.inactive_reason) return { text: 'Stopped', color: '#64748b' };
  return { text: 'Waiting for follow-up', color: '#d97706' };
}

const th = { textAlign: 'left', padding: '8px 10px', fontSize: 12, color: '#64748b', borderBottom: '1px solid rgba(148,163,184,0.3)' };
const td = { padding: '8px 10px', fontSize: 13, verticalAlign: 'top', borderBottom: '1px solid rgba(148,163,184,0.15)' };

export default function SentPanel({ onOpenLead }) {
  const [filter, setFilter] = useState('all');
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const seq = useRef(0);

  const load = useCallback(() => {
    const mine = ++seq.current;
    setLoading(true);
    return listSent({ filter, limit: PAGE, offset })
      .then((d) => { if (mine === seq.current) { setData(d); setError(''); } })
      .catch((err) => { if (mine === seq.current) setError(errText(err)); })
      .finally(() => { if (mine === seq.current) setLoading(false); });
  }, [filter, offset]);

  useEffect(() => { load(); }, [load]);

  const rows = data?.sent || [];
  const total = data?.total || 0;

  return (
    <div style={{ display: 'grid', gap: 12 }}>
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
        {FILTERS.map((f) => (
          <button key={f.key} type="button" onClick={() => { setFilter(f.key); setOffset(0); }}
            style={{ ...btn('#475569'), ...(filter === f.key ? { background: '#475569', color: '#fff' } : {}) }}>{f.label}</button>
        ))}
        <button type="button" onClick={load} disabled={loading} style={{ ...btn('#2563eb', loading), marginLeft: 'auto' }}>
          {loading ? <Loader2 size={14} className="spin" /> : <RefreshCw size={14} />} Refresh
        </button>
      </div>

      {error && <div style={errorBox}>{error}</div>}

      <div style={{ ...card, padding: 0, overflowX: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead>
            <tr>
              <th style={th}>Company</th>
              <th style={th}>Email 1 (day 1)</th>
              <th style={th}>Follow-up (day 4)</th>
              <th style={th}>Status</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const stage = sentStage(r);
              return (
                <tr key={r.id} tabIndex={0} style={{ cursor: onOpenLead ? 'pointer' : 'default' }}
                  aria-label={`Open ${r.company || r.email || `lead ${r.id}`}`}
                  onClick={() => onOpenLead && onOpenLead(r.id)}
                  onKeyDown={(e) => { if ((e.key === 'Enter' || e.key === ' ') && onOpenLead) { e.preventDefault(); onOpenLead(r.id); } }}>
                  <td style={td}><strong>{r.company || '(no name)'}</strong><div style={{ color: '#64748b' }}>{r.email}</div></td>
                  <td style={td}>{r.subject_1 || '(subject not stored)'}<div style={{ color: '#64748b' }}>{fmtTime(r.touch1_sent_at)}</div></td>
                  <td style={td}>
                    {r.touch2_sent_at
                      ? <>{r.subject_2 || '(subject not stored)'}<div style={{ color: '#64748b' }}>{fmtTime(r.touch2_sent_at)}</div></>
                      : r.replied_at || stage.text === 'Stopped'
                        ? <span style={{ color: '#64748b' }}>Not sent</span>
                        : <span style={{ color: '#64748b' }}>Due {r.touch2_due_at ? fmtTime(r.touch2_due_at) : 'in 4 days'}</span>}
                  </td>
                  <td style={td}><span style={{ color: stage.color, fontWeight: 700 }}>{stage.text}</span>
                    {r.replied_at && <div style={{ color: '#64748b' }}>{fmtTime(r.replied_at)}</div>}</td>
                </tr>
              );
            })}
            {!rows.length && !loading && (
              <tr><td style={{ ...td, color: '#64748b' }} colSpan={4}>Nothing here yet. Emails show up after they are sent.</td></tr>
            )}
          </tbody>
        </table>
      </div>

      {total > PAGE && (
        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          <button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))} style={btn('#475569', offset === 0)}>Previous</button>
          <span style={{ fontSize: 13, color: '#64748b' }}>{offset + 1} to {Math.min(total, offset + PAGE)} of {total}</span>
          <button type="button" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)} style={btn('#475569', offset + PAGE >= total)}>Next</button>
        </div>
      )}
    </div>
  );
}

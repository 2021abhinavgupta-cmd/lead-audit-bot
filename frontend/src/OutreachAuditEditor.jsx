import { useState, useEffect, useCallback } from 'react';
import { Loader2, Plus, Trash2, ArrowUp, ArrowDown, Upload, Save } from 'lucide-react';
import { getAudit, putAudit, uploadScreenshot, screenshotBlobUrl, SCREENSHOT_TYPES } from './outreachApi';
import { errText } from './apiErrors';
import { darkInput, btn, solidBtn, wordCount, todayIst } from './outreachUi';

// The hand made audit (owner decision D5) the day 1 email, the day 4
// breakdown and the client PDF are built from. The backend checks every copy
// rule on save and answers 422 with the full list of problems; nothing is
// saved until the list is empty. Read only while the lead is mid sequence.

const MAX_FINDINGS = 8;
const MAX_OBSERVATION_WORDS = 35;
const MAX_LABEL_WORDS = 10;
const READ_ONLY_STATUSES = ['sending_1', 'sent_1', 'sending_2', 'check_delivery'];
const SEVERITIES = ['high', 'medium', 'low'];
// Any dash, including the hyphen: the copy rules forbid them in outreach text.
const DASH_RE = /[-\u2010-\u2015\u2212]/;

const NUMBER_FIELDS = [
  { key: 'followers', label: 'Followers', int: true },
  { key: 'following', label: 'Following', int: true },
  { key: 'posts_count', label: 'Posts in total', int: true },
  { key: 'posts_last_30_days', label: 'Posts in the last 30 days', int: true },
  { key: 'median_likes', label: 'Typical likes per post', int: false },
  { key: 'median_comments', label: 'Typical comments per post', int: false },
];

const STAT_CHOICES = [
  { value: '', label: 'No stat line' },
  { value: 'last_post', label: 'Date of the last post (needs the last post date)' },
  { value: 'posts_30d', label: 'Posts in the last 30 days' },
  { value: 'typical_likes', label: 'Typical likes per post (needs likes and followers)' },
  { value: 'followers', label: 'Follower count' },
];

const blankFinding = () => ({ severity: 'medium', label: '', detail: '', why: '', fix: '' });

// The editor's form from a stored audit. Without a manual audit it starts
// from the automatic one (numbers and issue labels only, to be checked).
function formFrom(audit) {
  const manual = audit?.source === 'manual';
  const n = audit?.numbers || {};
  const findings = (audit?.findings || []).slice(0, MAX_FINDINGS).map((f) => ({
    severity: SEVERITIES.includes(f.severity) ? f.severity : 'medium',
    label: f.label || '', detail: f.detail || '', why: f.why || '', fix: f.fix || '',
  }));
  return {
    auditor: manual ? audit.auditor || '' : '',
    audited_on: manual && audit.audited_on ? String(audit.audited_on).slice(0, 10) : todayIst(),
    brand_observation: manual ? audit.brand_observation || '' : '',
    stat_choice: manual ? audit.stat_choice || '' : '',
    numbers: {
      ...Object.fromEntries(NUMBER_FIELDS.map((f) => [f.key, n[f.key] == null ? '' : String(n[f.key])])),
      last_post_date: n.last_post_date ? String(n.last_post_date).slice(0, 10) : '',
    },
    other: Array.isArray(n.other) ? n.other.map((o) => ({ label: o.label || '', value: o.value || '' })) : [],
    findings: findings.length ? findings : [blankFinding()],
  };
}

// "15,200" -> 15200. Anything that is not a plain number is sent as typed,
// so the backend's 422 names the field.
function toNumber(raw, isInt) {
  const text = String(raw ?? '').trim().replace(/,/g, '');
  if (!text) return null;
  const n = Number(text);
  if (!Number.isFinite(n) || (isInt && !Number.isInteger(n))) return raw;
  return n;
}

function payloadFrom(form) {
  const numbers = Object.fromEntries(NUMBER_FIELDS.map((f) => [f.key, toNumber(form.numbers[f.key], f.int)]));
  numbers.last_post_date = form.numbers.last_post_date || null;
  numbers.other = form.other.filter((o) => o.label.trim() || o.value.trim());
  return {
    auditor: form.auditor, audited_on: form.audited_on, brand_observation: form.brand_observation,
    stat_choice: form.stat_choice, numbers,
    findings: form.findings.map((f) => ({ severity: f.severity, label: f.label, detail: f.detail, why: f.why, fix: f.fix })),
  };
}

function Problems({ list }) {
  if (!list.length) return null;
  return (
    <ul style={{ margin: '4px 0 0', paddingLeft: 18, color: '#fca5a5', fontSize: 12 }}>
      {list.map((p, i) => <li key={i}>{p}</li>)}
    </ul>
  );
}

function Field({ name, children, problems }) {
  return (
    <label style={{ display: 'flex', flexDirection: 'column', gap: 4, color: '#94a3b8', fontSize: 12 }}>
      {name}
      {children}
      <Problems list={problems || []} />
    </label>
  );
}

// A stored screenshot, fetched with the API key (never a public URL).
function Thumb({ leadId, shot }) {
  const [url, setUrl] = useState('');
  const [error, setError] = useState('');
  useEffect(() => {
    let alive = true;
    let made = '';
    screenshotBlobUrl(leadId, shot.file)
      .then((u) => { made = u; if (alive) setUrl(u); else URL.revokeObjectURL(u); })
      .catch((err) => { if (alive) setError(errText(err)); });
    return () => { alive = false; if (made) URL.revokeObjectURL(made); };
  }, [leadId, shot.file]);
  return (
    <div style={{ width: 150, display: 'flex', flexDirection: 'column', gap: 4, fontSize: 11, color: '#94a3b8' }}>
      {url ? (
        <a href={url} target="_blank" rel="noreferrer" title="Open the full screenshot">
          <img src={url} alt={shot.caption || 'Screenshot'} style={{ width: 150, height: 100, objectFit: 'cover', borderRadius: 6, border: '1px solid rgba(255,255,255,0.15)' }} />
        </a>
      ) : (
        <div style={{ width: 150, height: 100, borderRadius: 6, border: '1px dashed rgba(255,255,255,0.2)', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
          {error ? 'Could not load' : <Loader2 size={14} className="spin" />}
        </div>
      )}
      <span>{shot.finding ? `Finding ${shot.finding}` : 'No finding'}{shot.caption ? `: ${shot.caption}` : ''}</span>
      {error && <span style={{ color: '#fca5a5' }}>{error}</span>}
    </div>
  );
}

export default function OutreachAuditEditor({ lead, onSaved, onDirty }) {
  const leadId = lead.id;
  const readOnly = READ_ONLY_STATUSES.includes(lead.status);
  const [loading, setLoading] = useState(true);
  const [manual, setManual] = useState(null);
  const [fromAuto, setFromAuto] = useState(false);
  const [form, setForm] = useState(null);
  const [savedForm, setSavedForm] = useState(null);
  const [saving, setSaving] = useState(false);
  const [problems, setProblems] = useState([]);
  const [message, setMessage] = useState('');
  const [note, setNote] = useState('');
  const [shotFile, setShotFile] = useState(null);
  const [shotCaption, setShotCaption] = useState('');
  const [shotFinding, setShotFinding] = useState('');
  const [uploading, setUploading] = useState(false);
  const [shotMessage, setShotMessage] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = await getAudit(leadId);
      const start = formFrom(data.manual || data.effective);
      setManual(data.manual);
      setFromAuto(!data.manual && !!data.effective);
      setForm(start);
      setSavedForm(start);
      setMessage('');
    } catch (err) {
      setMessage(errText(err));
    } finally {
      setLoading(false);
    }
  }, [leadId]);

  useEffect(() => { load(); }, [load]);

  const dirty = !!form && !!savedForm && JSON.stringify(form) !== JSON.stringify(savedForm);
  useEffect(() => { if (onDirty) onDirty(dirty); }, [dirty, onDirty]);

  if (loading && !form) return <div style={{ color: '#94a3b8', fontSize: 13 }}><Loader2 size={14} className="spin" /> Loading the audit...</div>;
  if (!form) return <div style={{ color: '#fca5a5', fontSize: 13 }}>{message || 'The audit could not be loaded.'}</div>;

  const set = (patch) => setForm((f) => ({ ...f, ...patch }));
  const setNumber = (key, value) => setForm((f) => ({ ...f, numbers: { ...f.numbers, [key]: value } }));
  const setFinding = (i, key, value) => setForm((f) => ({
    ...f, findings: f.findings.map((x, j) => (j === i ? { ...x, [key]: value } : x)),
  }));
  const moveFinding = (i, by) => setForm((f) => {
    const list = [...f.findings];
    const j = i + by;
    if (j < 0 || j >= list.length) return f;
    [list[i], list[j]] = [list[j], list[i]];
    return { ...f, findings: list };
  });
  const problemsFor = (prefix) => problems.filter((p) => p.startsWith(`${prefix}:`) || p.startsWith(`${prefix}.`)
    || p.startsWith(`${prefix}[`));

  const save = async () => {
    setSaving(true);
    setProblems([]);
    setMessage('');
    setNote('');
    try {
      const res = await putAudit(leadId, payloadFrom(form));
      const saved = formFrom(res.audit);
      setManual(res.audit);
      setFromAuto(false);
      setForm(saved);
      setSavedForm(saved);
      setNote(res.unqueued
        ? 'Saved. The lead was queued, so it is back to Ready: queue it again to render the new copy and PDF.'
        : 'Saved.');
      if (onSaved) onSaved(res);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      if (err?.response?.status === 422 && Array.isArray(detail?.problems)) {
        setProblems(detail.problems);
        setMessage(detail.message || 'The audit breaks the audit rules, so nothing was saved.');
      } else {
        setMessage(errText(err));
      }
    } finally {
      setSaving(false);
    }
  };

  const upload = async () => {
    setUploading(true);
    setShotMessage('');
    try {
      await uploadScreenshot(leadId, shotFile, shotCaption, shotFinding || null);
      const data = await getAudit(leadId);
      setManual(data.manual);
      setShotFile(null);
      setShotCaption('');
      setShotFinding('');
      setShotMessage('Screenshot added.');
    } catch (err) {
      setShotMessage(err?.response ? errText(err) : (err?.message || 'Upload failed.'));
    } finally {
      setUploading(false);
    }
  };

  const obsWords = wordCount(form.brand_observation);
  const obsDash = DASH_RE.test(form.brand_observation);
  const savedFindings = (manual?.findings || []).length;
  const shots = manual?.screenshots || [];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {readOnly && (
        <div style={{ color: '#fbbf24', fontSize: 12 }}>
          This lead is mid sequence, so its audit is read only (the copy and PDF in flight were built from it).
        </div>
      )}
      {fromAuto && !readOnly && (
        <div style={{ color: '#fbbf24', fontSize: 12 }}>
          No manual audit yet. The numbers and issues below come from the automatic audit: check every line in a real
          browser, write the observation, and add why and fix to each finding before saving.
        </div>
      )}
      {message && (
        <div style={{ color: '#fca5a5', fontSize: 13 }}>
          {message}
          {problems.length > 0 && <Problems list={problems} />}
        </div>
      )}
      {note && <div style={{ color: '#6ee7b7', fontSize: 13 }}>{note}</div>}

      <fieldset disabled={readOnly || saving} style={{ border: 'none', padding: 0, margin: 0, display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
          <Field name="Audited by" problems={problemsFor('auditor')}>
            <input style={darkInput} value={form.auditor} readOnly={readOnly} onChange={(e) => set({ auditor: e.target.value })} />
          </Field>
          <Field name="Audited on (India date)" problems={problemsFor('audited_on')}>
            <input type="date" style={darkInput} value={form.audited_on} readOnly={readOnly} onChange={(e) => set({ audited_on: e.target.value })} />
          </Field>
        </div>

        <Field name={`Brand observation: one specific thing about their Instagram (${obsWords} of ${MAX_OBSERVATION_WORDS} words)`}
          problems={problemsFor('brand_observation')}>
          <textarea style={{ ...darkInput, minHeight: 70, lineHeight: 1.5 }} value={form.brand_observation} readOnly={readOnly}
            onChange={(e) => set({ brand_observation: e.target.value })} />
          {obsWords > MAX_OBSERVATION_WORDS && <span style={{ color: '#fca5a5' }}>Too long: at most {MAX_OBSERVATION_WORDS} words.</span>}
          {obsDash && <span style={{ color: '#fbbf24' }}>Remove the dash: outreach copy allows no dashes (use a comma).</span>}
        </Field>

        <div>
          <div style={{ color: '#e2e8f0', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>Recorded numbers (only numbers recorded here may appear in the email)</div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(150px, 1fr))', gap: 8 }}>
            {NUMBER_FIELDS.map((f) => (
              <Field key={f.key} name={f.label} problems={problemsFor(`numbers.${f.key}`)}>
                <input style={darkInput} inputMode="decimal" value={form.numbers[f.key]} readOnly={readOnly}
                  onChange={(e) => setNumber(f.key, e.target.value)} />
              </Field>
            ))}
            <Field name="Last post date" problems={problemsFor('numbers.last_post_date')}>
              <input type="date" style={darkInput} value={form.numbers.last_post_date} readOnly={readOnly}
                onChange={(e) => setNumber('last_post_date', e.target.value)} />
            </Field>
          </div>
          <div style={{ marginTop: 8, display: 'flex', flexDirection: 'column', gap: 6 }}>
            {form.other.map((o, i) => (
              <div key={i} style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                <input style={{ ...darkInput, flex: '2 1 160px' }} placeholder="Other number: what it is" value={o.label} readOnly={readOnly}
                  onChange={(e) => set({ other: form.other.map((x, j) => (j === i ? { ...x, label: e.target.value } : x)) })} />
                <input style={{ ...darkInput, flex: '1 1 80px' }} placeholder="Value" value={o.value} readOnly={readOnly}
                  onChange={(e) => set({ other: form.other.map((x, j) => (j === i ? { ...x, value: e.target.value } : x)) })} />
                {!readOnly && (
                  <button type="button" style={btn('#f87171')} onClick={() => set({ other: form.other.filter((_, j) => j !== i) })}>
                    <Trash2 size={12} />
                  </button>
                )}
                <Problems list={problemsFor(`numbers.other[${i + 1}]`)} />
              </div>
            ))}
            {!readOnly && form.other.length < 10 && (
              <button type="button" style={{ ...btn('#94a3b8'), alignSelf: 'flex-start' }}
                onClick={() => set({ other: [...form.other, { label: '', value: '' }] })}>
                <Plus size={12} /> Other number
              </button>
            )}
          </div>
        </div>

        <Field name="Stat line in the day 1 email" problems={problemsFor('stat_choice')}>
          <select style={darkInput} value={form.stat_choice} onChange={(e) => set({ stat_choice: e.target.value })}>
            {STAT_CHOICES.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
          </select>
        </Field>

        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div style={{ color: '#e2e8f0', fontSize: 13, fontWeight: 600 }}>
            Findings ({form.findings.length} of {MAX_FINDINGS}; the day 4 breakdown needs at least 3)
          </div>
          <Problems list={problems.filter((p) => p.startsWith('findings:'))} />
          {form.findings.map((f, i) => {
            const labelWords = wordCount(f.label);
            return (
              <div key={i} style={{ border: '1px solid rgba(255,255,255,0.12)', borderRadius: 10, padding: 10, display: 'flex', flexDirection: 'column', gap: 6 }}>
                <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                  <b style={{ color: '#e2e8f0', fontSize: 13 }}>Finding {i + 1}</b>
                  <select style={darkInput} value={f.severity} onChange={(e) => setFinding(i, 'severity', e.target.value)}>
                    {SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}
                  </select>
                  {!readOnly && (
                    <span style={{ marginLeft: 'auto', display: 'flex', gap: 4 }}>
                      <button type="button" style={btn('#94a3b8', i === 0)} disabled={i === 0} title="Move up" onClick={() => moveFinding(i, -1)}><ArrowUp size={12} /></button>
                      <button type="button" style={btn('#94a3b8', i === form.findings.length - 1)} disabled={i === form.findings.length - 1} title="Move down" onClick={() => moveFinding(i, 1)}><ArrowDown size={12} /></button>
                      <button type="button" style={btn('#f87171', form.findings.length <= 1)} disabled={form.findings.length <= 1} title="Remove"
                        onClick={() => set({ findings: form.findings.filter((_, j) => j !== i) })}><Trash2 size={12} /></button>
                    </span>
                  )}
                </div>
                <Field name={`Label (${labelWords} of ${MAX_LABEL_WORDS} words)`} problems={problemsFor(`findings[${i + 1}].label`)}>
                  <input style={darkInput} value={f.label} readOnly={readOnly} onChange={(e) => setFinding(i, 'label', e.target.value)} />
                  {labelWords > MAX_LABEL_WORDS && <span style={{ color: '#fca5a5' }}>Too long: at most {MAX_LABEL_WORDS} words.</span>}
                </Field>
                {['detail', 'why', 'fix'].map((key) => (
                  <Field key={key} name={{ detail: 'Detail: what you saw', why: 'Why it matters (client PDF)', fix: 'Fix (client PDF)' }[key]}
                    problems={problemsFor(`findings[${i + 1}].${key}`)}>
                    <textarea style={{ ...darkInput, minHeight: 48, lineHeight: 1.4 }} value={f[key]} readOnly={readOnly}
                      onChange={(e) => setFinding(i, key, e.target.value)} />
                  </Field>
                ))}
                <Problems list={problems.filter((p) => p.startsWith(`findings[${i + 1}]:`))} />
              </div>
            );
          })}
          {!readOnly && form.findings.length < MAX_FINDINGS && (
            <button type="button" style={{ ...btn('#94a3b8'), alignSelf: 'flex-start' }}
              onClick={() => set({ findings: [...form.findings, blankFinding()] })}>
              <Plus size={12} /> Add finding
            </button>
          )}
          {!readOnly && savedFindings > 0 && <div style={{ color: '#94a3b8', fontSize: 11 }}>Screenshots are linked to a finding by its number, so moving a finding changes which screenshot goes with it.</div>}
        </div>
      </fieldset>

      {!readOnly && (
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
          <button type="button" style={solidBtn('#10b981', saving || !dirty)} disabled={saving || !dirty} onClick={save}>
            {saving ? <Loader2 size={14} className="spin" /> : <Save size={14} />} Save audit
          </button>
          {dirty && problems.length === 0 && <span style={{ color: '#fbbf24', fontSize: 12 }}>Unsaved changes</span>}
          {problems.length > 0 && (
            <span style={{ color: '#fca5a5', fontSize: 12 }}>
              Not saved: {problems.length} problem{problems.length === 1 ? '' : 's'}, listed at the top and next to each field.
            </span>
          )}
          {!dirty && manual && <span style={{ color: '#94a3b8', fontSize: 12 }}>Saved audit from {String(manual.audited_on || '').slice(0, 10)}</span>}
        </div>
      )}

      <div style={{ borderTop: '1px solid rgba(255,255,255,0.1)', paddingTop: 10, display: 'flex', flexDirection: 'column', gap: 8 }}>
        <div style={{ color: '#e2e8f0', fontSize: 13, fontWeight: 600 }}>Screenshots ({shots.length})</div>
        {shots.length > 0 && (
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
            {shots.map((s) => <Thumb key={s.file} leadId={leadId} shot={s} />)}
          </div>
        )}
        {!manual && <div style={{ color: '#94a3b8', fontSize: 12 }}>Save the manual audit first, then add screenshots.</div>}
        {manual && !readOnly && (
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
            <input type="file" accept={SCREENSHOT_TYPES.join(',')} disabled={uploading}
              onChange={(e) => { setShotFile(e.target.files?.[0] || null); setShotMessage(''); }}
              style={{ color: '#cbd5e1', fontSize: 12, maxWidth: 220 }} />
            <input style={{ ...darkInput, flex: '1 1 140px' }} placeholder="Caption (for you, not sent)" value={shotCaption}
              onChange={(e) => setShotCaption(e.target.value)} />
            <select style={darkInput} value={shotFinding} onChange={(e) => setShotFinding(e.target.value)}>
              <option value="">No finding</option>
              {Array.from({ length: savedFindings }, (_, k) => <option key={k} value={k + 1}>Finding {k + 1}</option>)}
            </select>
            <button type="button" style={btn('#38bdf8', uploading || !shotFile)} disabled={uploading || !shotFile} onClick={upload}>
              {uploading ? <Loader2 size={12} className="spin" /> : <Upload size={12} />} Upload
            </button>
            <span style={{ color: '#94a3b8', fontSize: 11, flexBasis: '100%' }}>PNG or JPEG, at most 5 MB.</span>
          </div>
        )}
        {shotMessage && <div style={{ color: shotMessage === 'Screenshot added.' ? '#6ee7b7' : '#fca5a5', fontSize: 12 }}>{shotMessage}</div>}
      </div>
    </div>
  );
}

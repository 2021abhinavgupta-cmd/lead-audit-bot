import { useState, useEffect } from 'react';
import { Loader2, Trash2, Upload, ImageOff } from 'lucide-react';
import { uploadScreenshot, screenshotBlobUrl, deleteScreenshot, SCREENSHOT_TYPES } from './outreachApi';
import { errText } from './apiErrors';
import { input, btn } from './outreachUi';

// The audit's screenshots as a list: a thumbnail, its caption, which finding
// it belongs to (the client PDF prints it under that finding) and a Delete
// button. Adding one is here too. A change puts a lead that had its emails
// made back to draft (the PDF changes), and nothing changes mid sequence.

const ink = 'var(--ink, #1b2236)';
const soft = 'var(--ink-soft, #4a5370)';
const line = 'var(--line, #dfe3ec)';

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
  const box = { width: 132, height: 88, borderRadius: 8, border: `1px solid ${line}`, flexShrink: 0 };
  if (url) {
    return (
      <a href={url} target="_blank" rel="noreferrer" title="Open the full screenshot">
        <img src={url} alt={shot.caption || 'Screenshot'} style={{ ...box, objectFit: 'cover', display: 'block' }} />
      </a>
    );
  }
  return (
    <div style={{ ...box, display: 'flex', alignItems: 'center', justifyContent: 'center', color: soft, background: '#f8fafc' }}
      title={error || 'Loading'}>
      {error ? <ImageOff size={18} /> : <Loader2 size={16} className="spin" />}
    </div>
  );
}

export default function OutreachScreenshots({ leadId, audit, readOnly, onChanged }) {
  const [file, setFile] = useState(null);
  const [caption, setCaption] = useState('');
  const [finding, setFinding] = useState('');
  const [busy, setBusy] = useState('');
  const [message, setMessage] = useState({ text: '', ok: false });
  const [fileKey, setFileKey] = useState(0);
  const shots = audit?.screenshots || [];
  const findings = audit?.findings || [];

  const findingName = (n) => {
    const f = findings[n - 1];
    return f ? `Finding ${n}: ${f.label}` : `Finding ${n}`;
  };

  const remove = async (shot) => {
    if (!window.confirm('Delete this screenshot? It is removed from the audit and the PDF.')) return;
    setBusy(shot.file);
    setMessage({ text: '', ok: false });
    try {
      const res = await deleteScreenshot(leadId, shot.file);
      setMessage({
        ok: true,
        text: res.unqueued ? 'Deleted. The emails had been made, so the lead is back to draft: press Make emails again.' : 'Deleted.',
      });
      if (onChanged) onChanged();
    } catch (err) {
      setMessage({ text: errText(err), ok: false });
    } finally {
      setBusy('');
    }
  };

  const upload = async () => {
    setBusy('upload');
    setMessage({ text: '', ok: false });
    try {
      await uploadScreenshot(leadId, file, caption, finding || null);
      setFile(null);
      setCaption('');
      setFinding('');
      setFileKey((k) => k + 1);
      setMessage({ text: 'Screenshot added.', ok: true });
      if (onChanged) onChanged();
    } catch (err) {
      setMessage({ text: err?.response ? errText(err) : (err?.message || 'Upload failed.'), ok: false });
    } finally {
      setBusy('');
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div style={{ fontWeight: 650, color: ink, fontSize: 14 }}>Screenshots ({shots.length})</div>
      {shots.length === 0 && (
        <div style={{ color: soft, fontSize: 13 }}>
          {audit ? 'No screenshots yet. A marked screenshot under a finding makes the PDF much clearer.' : 'Screenshots can be added once the audit is saved.'}
        </div>
      )}
      {shots.length > 0 && (
        <ul style={{ listStyle: 'none', margin: 0, padding: 0, display: 'flex', flexDirection: 'column', gap: 8 }}>
          {shots.map((s) => (
            <li key={s.file} style={{ display: 'flex', gap: 12, alignItems: 'center', border: `1px solid ${line}`, borderRadius: 10, padding: 8, background: '#fff' }}>
              <Thumb leadId={leadId} shot={s} />
              <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 3 }}>
                <div style={{ color: ink, fontSize: 13.5, fontWeight: 600 }}>{s.caption || <span style={{ color: soft, fontWeight: 400 }}>No caption</span>}</div>
                <div style={{ color: soft, fontSize: 12.5 }}>
                  {s.finding ? `Shown under ${findingName(s.finding)}` : 'Not linked to a finding: shown on a "More evidence" page'}
                </div>
              </div>
              {!readOnly && (
                <button type="button" style={btn('#b91c1c', !!busy)} disabled={!!busy} onClick={() => remove(s)}
                  aria-label={`Delete screenshot ${s.caption || s.file}`}>
                  {busy === s.file ? <Loader2 size={13} className="spin" /> : <Trash2 size={13} />} Delete
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {audit && !readOnly && (
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', borderTop: `1px dashed ${line}`, paddingTop: 10 }}>
          <span style={{ color: ink, fontSize: 13, fontWeight: 600, flexBasis: '100%' }}>Add a screenshot</span>
          <input key={fileKey} type="file" accept={SCREENSHOT_TYPES.join(',')} disabled={!!busy}
            onChange={(e) => { setFile(e.target.files?.[0] || null); setMessage({ text: '', ok: false }); }}
            style={{ fontSize: 12, maxWidth: 220, color: soft }} />
          <input style={{ ...input, flex: '1 1 160px' }} placeholder="Caption (printed under it in the PDF)" value={caption}
            onChange={(e) => setCaption(e.target.value)} />
          <select style={input} value={finding} onChange={(e) => setFinding(e.target.value)}>
            <option value="">No finding</option>
            {findings.map((f, k) => <option key={k} value={k + 1}>{findingName(k + 1)}</option>)}
          </select>
          <button type="button" style={btn('#0e7a5c', !!busy || !file)} disabled={!!busy || !file} onClick={upload}>
            {busy === 'upload' ? <Loader2 size={12} className="spin" /> : <Upload size={12} />} Upload
          </button>
          <span style={{ color: soft, fontSize: 11.5, flexBasis: '100%' }}>
            PNG or JPEG, at most 5 MB. The caption follows the email writing rules (no dashes, only numbers recorded in the audit).
          </span>
        </div>
      )}
      {message.text && <div style={{ color: message.ok ? '#0e7a5c' : '#b91c1c', fontSize: 12.5 }}>{message.text}</div>}
    </div>
  );
}

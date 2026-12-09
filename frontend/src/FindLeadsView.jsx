import { useCallback, useEffect, useRef, useState } from 'react';
import { Loader2, Search, Square, ArrowRight, Download, CheckCircle2, AlertTriangle } from 'lucide-react';
import { startFindLeads, findLeadsStatus, cancelFindLeads, guessIndustry, downloadLeadsCsv } from './findLeadsApi';
import { getMeta } from './outreachApi';
import { errText } from './apiErrors';
import './shell.css';

// Step 1 of the outreach flow: one form, one button. The server does the
// rest (outreach/prospect.py) and never sends or queues anything.

const QUICK_PICKS = [
  ['skincare brand', 'd2c_ecommerce'],
  ['clothing brand', 'd2c_ecommerce'],
  ['dermatology clinic', 'healthcare_aesthetics'],
  ['dental clinic', 'healthcare_aesthetics'],
  ['real estate developer', 'real_estate'],
  ['cafe', 'restaurants_fnb'],
  ['coaching institute', 'edtech_coaching'],
];

const MARKETS = [['india', 'India'], ['uae', 'UAE'], ['uk_sg', 'UK / Singapore']];

const SKIP_LABELS = {
  off_target: 'off target (B2B, agri, textile, IT)',
  no_website: 'no website',
  no_instagram: 'no Instagram on their site',
  duplicate: 'already in Review',
  instagram_unreadable: 'Instagram not readable',
  instagram_error: 'Instagram did not open',
  instagram_paused: 'Instagram paused',
  low_score: 'score too low',
  no_name: 'no name',
  rejected: 'not accepted',
};

const POLL_RUNNING_MS = 2500;

export default function FindLeadsView({ onOpenReview }) {
  const [niche, setNiche] = useState('');
  const [city, setCity] = useState('Mumbai');
  const [target, setTarget] = useState(10);
  const [industry, setIndustry] = useState('');
  const [industryTouched, setIndustryTouched] = useState(false);
  const [geography, setGeography] = useState('india');
  const [sellsD2c, setSellsD2c] = useState(true);
  const [sendableOnly, setSendableOnly] = useState(true);
  const [override, setOverride] = useState(false);
  const [industries, setIndustries] = useState({});
  const [job, setJob] = useState(null);
  const [problem, setProblem] = useState('');
  const [starting, setStarting] = useState(false);
  const [csvBusy, setCsvBusy] = useState(false);
  const pollRef = useRef(null);

  useEffect(() => {
    getMeta().then((m) => setIndustries(m.industries || {})).catch(() => {});
  }, []);

  const refresh = useCallback(async () => {
    try {
      const j = await findLeadsStatus();
      setJob(j);
      return j;
    } catch (err) {
      setProblem(errText(err));
      return null;
    }
  }, []);

  // Load the current or last run once, then poll only while one is running.
  useEffect(() => { refresh(); }, [refresh]);
  useEffect(() => {
    clearInterval(pollRef.current);
    if (job?.running) pollRef.current = setInterval(refresh, POLL_RUNNING_MS);
    return () => clearInterval(pollRef.current);
  }, [job?.running, refresh]);

  // Pick the industry from the niche until the owner chooses one by hand.
  useEffect(() => {
    if (industryTouched || !niche.trim()) return undefined;
    const t = setTimeout(() => {
      guessIndustry(niche.trim()).then(setIndustry).catch(() => {});
    }, 350);
    return () => clearTimeout(t);
  }, [niche, industryTouched]);

  const start = async (e) => {
    e?.preventDefault();
    setProblem('');
    setStarting(true);
    try {
      const j = await startFindLeads({
        niche: niche.trim(), city: city.trim(), target: Number(target) || 10,
        industry: industry || undefined, geography, sells_d2c: sellsD2c, min_score: sendableOnly ? 4 : 3,
        override,
      });
      setJob(j);
    } catch (err) {
      setProblem(errText(err));
      if (err?.response?.status === 409) refresh();
    } finally {
      setStarting(false);
    }
  };

  const stop = async () => {
    try {
      const r = await cancelFindLeads();
      setJob(r.job);
    } catch (err) {
      setProblem(errText(err));
    }
  };

  const exportCsv = async () => {
    setCsvBusy(true);
    try {
      await downloadLeadsCsv();
    } catch (err) {
      setProblem(`Could not download the spreadsheet: ${errText(err)}`);
    } finally {
      setCsvBusy(false);
    }
  };

  const running = !!job?.running;
  const added = (job?.results || []).filter((r) => r.outcome === 'added');
  const skipped = (job?.results || []).filter((r) => r.outcome !== 'added');
  const progressPct = job?.candidates ? Math.min(100, Math.round((job.checked / job.candidates) * 100)) : 0;
  const targetPct = job?.target ? Math.min(100, Math.round((job.added / job.target) * 100)) : 0;

  return (
    <div className="fl">
      <header>
        <h1>Find leads</h1>
        <p className="fl-lede">
          Say what kind of business and where. The app finds them on Google Maps, opens the Instagram linked from
          their website, scores each one against the brief and puts the good ones in Review & send with their
          numbers and issues filled in. Nothing is emailed from here.
        </p>
      </header>

      <form className="fl-form" onSubmit={start} aria-label="Find leads">
        <div className="fl-sentence">
          <span>Find</span>
          <input className="fl-count" type="number" min={1} max={30} value={target} aria-label="How many leads"
            onChange={(e) => setTarget(e.target.value)} disabled={running} />
          <input className="fl-niche" type="text" placeholder="skincare brands" value={niche} aria-label="Kind of business"
            onChange={(e) => setNiche(e.target.value)} disabled={running} maxLength={120} required />
          <span>in</span>
          <input className="fl-city" type="text" placeholder="Mumbai" value={city} aria-label="City or area"
            onChange={(e) => setCity(e.target.value)} disabled={running} maxLength={120} required />
        </div>

        <div className="fl-picks">
          <span>Try:</span>
          {QUICK_PICKS.map(([text, ind]) => (
            <button key={text} type="button" className="fl-pick" disabled={running}
              onClick={() => { setNiche(text); setIndustry(ind); setIndustryTouched(true); }}>
              {text}
            </button>
          ))}
        </div>

        <div className="fl-settings">
          <label className="fl-field">
            Industry (picked from what you typed)
            <select value={industry} disabled={running}
              onChange={(e) => { setIndustry(e.target.value); setIndustryTouched(true); }}>
              {!industry && <option value="">Choose</option>}
              {Object.entries(industries).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
            </select>
          </label>
          <div className="fl-field">
            Market (picks the email wording)
            <div className="fl-seg" role="group" aria-label="Market">
              {MARKETS.map(([key, text]) => (
                <button key={key} type="button" aria-pressed={geography === key} disabled={running}
                  onClick={() => setGeography(key)}>{text}</button>
              ))}
            </div>
          </div>
          <div className="fl-field">
            <label className="fl-check">
              <input type="checkbox" checked={sellsD2c} onChange={(e) => setSellsD2c(e.target.checked)} disabled={running} />
              These businesses sell straight to customers
            </label>
            <label className="fl-check">
              <input type="checkbox" checked={sendableOnly} onChange={(e) => setSendableOnly(e.target.checked)}
                disabled={running} />
              Only add leads good enough to email (score 4 of 5)
            </label>
            <label className="fl-check" title="Adds small, low score accounts too and ticks Send anyway on each lead, so they can still be queued and emailed.">
              <input type="checkbox" checked={override} onChange={(e) => setOverride(e.target.checked)}
                disabled={running} />
              <b>Override:</b> also add small or low score accounts and allow sending to them
            </label>
          </div>
        </div>

        <div className="fl-go">
          {running ? (
            <button type="button" className="fl-btn-quiet" onClick={stop}><Square size={14} /> Stop</button>
          ) : (
            <button type="submit" className="fl-btn" disabled={starting || !niche.trim() || !city.trim()}>
              {starting ? <Loader2 size={18} className="spin" /> : <Search size={18} />} Find leads
            </button>
          )}
          <p className="fl-note">
            Instagram is read gently, about 20 profiles an hour, so a run of 10 can take a while. You can leave this
            page; the run keeps going and good leads appear in Review as they are found.
          </p>
        </div>
        {problem && <div className="fl-problem" role="alert">{problem}</div>}
      </form>

      {job && (
        <section className="fl-run" aria-live="polite" aria-label="Progress">
          <div className="fl-run-head">
            <div className="fl-stage">
              {running ? <Loader2 size={17} className="spin" style={{ flexShrink: 0, marginTop: 3 }} />
                : job.state === 'failed' ? <AlertTriangle size={17} color="#c0262d" style={{ flexShrink: 0, marginTop: 3 }} />
                  : <CheckCircle2 size={17} color="#0e7a5c" style={{ flexShrink: 0, marginTop: 3 }} />}
              <span>{job.stage}</span>
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              {added.length > 0 && (
                <button type="button" className="fl-btn-quiet" onClick={onOpenReview}>
                  Review these leads <ArrowRight size={14} />
                </button>
              )}
              <button type="button" className="fl-btn-quiet" onClick={exportCsv} disabled={csvBusy}>
                {csvBusy ? <Loader2 size={14} className="spin" /> : <Download size={14} />} Spreadsheet
              </button>
            </div>
          </div>

          <div className="fl-bar" role="progressbar" aria-valuemin={0} aria-valuemax={100}
            aria-valuenow={running ? progressPct : targetPct} aria-label="Leads found">
            <span style={{ width: `${Math.max(running ? progressPct : targetPct, job.added ? targetPct : 0)}%` }} />
          </div>

          <div className="fl-counts">
            <div className="fl-count-item is-added"><b>{job.added}</b><span>added of {job.target}</span></div>
            <div className="fl-count-item"><b>{job.checked}</b><span>checked of {job.candidates || '?'} found</span></div>
            <div className="fl-count-item"><b>{skipped.length}</b><span>skipped</span></div>
          </div>

          {added.length > 0 && (
            <div>
              <h2 className="fl-section-title">Added to Review</h2>
              <ul className="fl-list">
                {added.map((r) => (
                  <li key={`${r.lead_id}-${r.handle}`} className="fl-row">
                    <div className="fl-row-name">
                      {r.company}
                      <small>@{r.handle}{r.followers ? `, ${Number(r.followers).toLocaleString('en-IN')} followers` : ''}</small>
                    </div>
                    <div className="fl-row-why">
                      {r.reason}
                      {r.suggestion && <q>Suggested note: {r.suggestion}</q>}
                    </div>
                    <span className={`fl-tag ${r.email ? 'ok' : 'warn'}`}>
                      {r.email ? `Score ${r.score ?? '?'} of 5` : 'Needs email'}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {skipped.length > 0 && (
            <details className="fl-skips">
              <summary>Why {skipped.length} were skipped</summary>
              <div className="fl-skip-counts">
                {Object.entries(job.skipped_by_reason || {}).map(([code, n]) => (
                  <span key={code}>{n} {SKIP_LABELS[code] || code}</span>
                ))}
              </div>
              <ul className="fl-list">
                {skipped.map((r, i) => (
                  <li key={`${i}-${r.company}`} className="fl-row">
                    <div className="fl-row-name">
                      {r.company}
                      {r.handle && <small>@{r.handle}</small>}
                    </div>
                    <div className="fl-row-why">{r.reason}</div>
                    <span className="fl-tag off">{SKIP_LABELS[r.reason_code] || 'skipped'}</span>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </section>
      )}
    </div>
  );
}

import { useState, useEffect, useCallback, useRef } from 'react';
import { Send, Loader2, X, RefreshCw, Archive, Plus, Clock, Megaphone, Download, HelpCircle, Upload, Search } from 'lucide-react';
import { downloadLeadsCsv } from './findLeadsApi';
import {
  getMeta, listLeads, createLead, sendingStatus, startBatch, batchProgress, cancelBatch, followups, runFollowups,
  followupsLastRun, offTargetPreview, archiveOffTarget, describeSendError, importSheet, lookupLead,
} from './outreachApi';
import { errText } from './apiErrors';
import OutreachLeadDrawer from './OutreachLeadDrawer.jsx';
import RepliesPanel, { AnalyticsTable } from './RepliesPanel.jsx';
import SentPanel from './SentPanel.jsx';
import { card, btn, solidBtn, input, errorBox, warnBox, okBox, fmtTime, label, useDialog, onRowKey, tourSeen } from './outreachUi';
import { stageOf, stageCounts, sortForList, SIDE_GROUPS } from './outreachNext';
import { ProgressStrip, LeadCard, SendCard, Tour } from './OutreachGuide.jsx';

// The outreach pipeline (owner brief, D1 to D8): leads added from Social,
// Full Audit or Import, researched and audited by hand, queued (copy and PDF
// rendered by the server), then sent in batches of one geography. Every
// email text shown here comes from the server; nothing here writes copy.

// Which group of leads the list shows: one of the four steps, a side group
// under "More filters", 'archived', or '' for every lead that is not archived.
const groupMatches = (group, lead) => {
  const key = stageOf(lead);
  if (!group) return key !== 'archived';
  return key === group;
};

// The whole flow in five steps, shown (collapsible) at the top of the list.
const HOW_IT_WORKS = [
  ['Find', 'Leads come from Find leads (step 1 in the menu), Import or by hand below. Each gets a score out of 5 from its Instagram.'],
  ['Audit', 'Claude opens the website and the public Instagram, records only the numbers it can see, and writes one observation and 3 to 5 findings.'],
  ['Make emails', 'Make emails writes the first email, the follow-up and the PDF from the audit. Nothing is sent.'],
  ['You read and send', 'You read both emails, then send a group: the ready leads of one country, one at a time, a few minutes apart.'],
  ['Follow-ups and replies', 'Day 4, only if there is no reply, one follow-up goes with the PDF. Any reply stops it; you answer replies by hand. Never a third email.'],
];

const SKIP_TEXT = {
  paused: 'Skipped: sending is paused.',
  weekend: 'Skipped: follow-ups do not go out at weekends.',
  outside_hours: 'Skipped: outside 09:00 to 19:00 India time on a weekday.',
  busy: 'Skipped: a batch or the scheduler was sending at the time (busy). The scheduler tries again later.',
  reply_check_failed: 'Skipped: the reply check failed, so nothing was sent (a reply must always stop the follow-up).',
};

// The off target dialog's frame: a modal that takes focus and closes on Escape.
function DialogFrame({ label: name, onClose, children }) {
  const ref = useDialog(onClose);
  return (
    <div style={{ position: 'fixed', inset: 0, background: 'rgba(2,6,23,0.6)', zIndex: 30, display: 'flex', alignItems: 'center', justifyContent: 'center' }}
      onClick={onClose}>
      <div ref={ref} tabIndex={-1} role="dialog" aria-modal="true" aria-label={name} className="glass"
        style={{ width: 'min(860px, 96vw)', maxHeight: '86vh', overflowY: 'auto', padding: 20, display: 'flex', flexDirection: 'column', gap: 10, outline: 'none' }}
        onClick={(e) => e.stopPropagation()}>
        {children}
      </div>
    </div>
  );
}

const TAB_TITLES = {
  leads: ['Review & send', 'Four steps: find the lead, check it, read its emails, send. Open a lead to see its next step. The follow-up goes by itself 4 days later, only if there is no reply.'],
  sent: ['Sent & follow-ups', 'Every email that went out: day 1, the follow-up 4 days later, and who replied. Click a row to open the lead.'],
  replies: ['Replies','Everyone who answered an outreach email. Tag each one so the hot leads do not get lost.'],
  analytics: ['Results', 'One row per week: emails sent, replies and positive replies.'],
};

export default function OutreachView({ unreadReplies = 0, onUnreadChange, initialTab = 'leads' }) {
  const [tab, setTab] = useState(initialTab);
  const [csvBusy, setCsvBusy] = useState(false);
  const [meta, setMeta] = useState(null);
  const [leads, setLeads] = useState([]);
  const [group, setGroup] = useState('');
  const [moreOpen, setMoreOpen] = useState(false);
  const [listCountry, setListCountry] = useState('');
  const [tourOpen, setTourOpen] = useState(() => !tourSeen());
  const [geography, setGeography] = useState('');
  const [selected, setSelected] = useState(new Set());
  const [openId, setOpenId] = useState(null);
  const [message, setMessage] = useState('');
  const [sending, setSending] = useState(null);
  const [progress, setProgress] = useState(null);
  const [starting, setStarting] = useState(false);
  const [batchMessage, setBatchMessage] = useState('');
  const [fu, setFu] = useState({ followups: [], running: false });
  const [lastRun, setLastRun] = useState(null);
  const [fuBusy, setFuBusy] = useState(false);
  const [fuMessage, setFuMessage] = useState('');
  const [off, setOff] = useState(null);       // { loading } | { data, ticked: Set, busy, result, error }
  const [add, setAdd] = useState({ company: '', email: '', instagram_handle: '', geography: 'india' });
  const [adding, setAdding] = useState(false);
  const [sheetBusy, setSheetBusy] = useState(false);
  const [sheetResult, setSheetResult] = useState(null);
  const [sheetError, setSheetError] = useState('');
  const [lookupState, setLookupState] = useState(null);
  const sheetInput = useRef(null);
  const mounted = useRef(true);
  const wasRunning = useRef(false);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const loadLeads = useCallback(() => listLeads({ include_archived: true })
    .then((rows) => { if (mounted.current) setLeads(rows); })
    .catch((err) => { if (mounted.current) setMessage(errText(err)); }), []);
  const loadStatus = useCallback(() => sendingStatus()
    .then((s) => { if (mounted.current) setSending(s); })
    .catch(() => {}), []);
  const loadProgress = useCallback(() => batchProgress()
    .then((p) => { if (mounted.current) setProgress(p); return p; })
    .catch(() => null), []);
  const loadFollowups = useCallback(() => followups()
    .then((d) => { if (mounted.current) setFu(d); })
    .catch((err) => { if (mounted.current) setFuMessage(errText(err)); }), []);
  const loadLastRun = useCallback(() => followupsLastRun()
    .then((d) => { if (mounted.current) setLastRun(d); return d; })
    .catch(() => null), []);

  useEffect(() => {
    getMeta().then((m) => { if (mounted.current) setMeta(m); }).catch((err) => { if (mounted.current) setMessage(errText(err)); });
    loadLeads();
    loadStatus();
    loadProgress();
    loadFollowups();
    loadLastRun();
  }, [loadLeads, loadStatus, loadProgress, loadFollowups, loadLastRun]);

  // Batch progress every 4 s while a batch runs; the interval stops on unmount.
  const batchRunning = !!progress?.running;
  useEffect(() => {
    if (!batchRunning) return undefined;
    const t = setInterval(loadProgress, 4000);
    return () => clearInterval(t);
  }, [batchRunning, loadProgress]);
  useEffect(() => {
    if (batchRunning) { wasRunning.current = true; return; }
    if (wasRunning.current) {
      wasRunning.current = false;
      loadLeads(); loadStatus(); loadFollowups();
    }
  }, [batchRunning, loadLeads, loadStatus, loadFollowups]);

  // The follow-up run started here: its result every 4 s until it finishes.
  const fuRunning = !!lastRun?.running;
  useEffect(() => {
    if (!fuRunning) return undefined;
    const t = setInterval(() => {
      loadLastRun().then((d) => { if (d && !d.running) { loadFollowups(); loadLeads(); loadStatus(); } });
    }, 4000);
    return () => clearInterval(t);
  }, [fuRunning, loadLastRun, loadFollowups, loadLeads, loadStatus]);

  const geographies = meta?.geographies || {};
  const counts = stageCounts(leads);
  const visible = sortForList(leads.filter((l) => groupMatches(group, l) && (!listCountry || l.geography === listCountry)));
  // The step to do next: the furthest one with leads waiting for you.
  const focusKey = counts.review ? 'review' : counts.check ? 'check' : counts.find ? 'find' : '';

  // One batch = queued leads of the one chosen geography (never mixed).
  const batchLeads = leads.filter((l) => selected.has(l.id));
  const allQueued = batchLeads.length > 0 && batchLeads.every((l) => l.status === 'queued' && !l.archived_at && l.geography === geography);
  const weekly = sending?.weekly;
  const daily = sending?.daily;
  // The day 1 room the server allows: the smaller of this week's and the last
  // 24 hours' room, minus the sends held back for follow-ups due this week
  // (day1_remaining; the server refuses a bigger batch with followup_reserve).
  const sendsLeft = sending?.day1_remaining ?? Math.min(weekly?.remaining ?? Infinity, daily?.remaining ?? Infinity);
  const withinCap = batchLeads.length <= sendsLeft;
  // The weekly prep job's lock: the server refuses sends until it ends (423 prep_running).
  const prepLocked = !!sending?.prep_lock?.on;
  const canSendBatch = !!geography && geography !== 'other' && allQueued && withinCap && !batchRunning && !starting && !prepLocked;
  const queuedInGeography = leads.filter((l) => l.status === 'queued' && !l.archived_at && l.geography === geography);
  const selectable = (l) => !!geography && l.status === 'queued' && !l.archived_at && l.geography === geography;

  const queuedAll = leads.filter((l) => l.status === 'queued' && !l.archived_at);
  const sendCountries = Object.entries(geographies).filter(([k]) => k !== 'other' && queuedAll.some((l) => l.geography === k));
  // With ready leads in only one country (or none chosen yet) the country is picked for you.
  const countryKeys = sendCountries.map(([k]) => k).join(',');
  useEffect(() => {
    if (geography || !countryKeys) return;
    const best = countryKeys.split(',').sort((a, b) => queuedAll.filter((l) => l.geography === b).length - queuedAll.filter((l) => l.geography === a).length)[0];
    setGeography(best);
  }, [geography, countryKeys]); // eslint-disable-line react-hooks/exhaustive-deps
  const chooseGeography = (g) => { setGeography(g); setSelected(new Set()); setBatchMessage(''); };
  const toggle = (id) => setSelected((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });

  const sendBatch = async () => {
    if (!canSendBatch) return;
    const ids = batchLeads.map((l) => l.id);
    // The send card spells out exactly what happens; its one button is the confirmation.
    setStarting(true);
    setBatchMessage('');
    try {
      await startBatch(ids);
      setSelected(new Set());
      await loadProgress();
    } catch (err) {
      setBatchMessage(describeSendError(err));
    } finally {
      setStarting(false);
      loadStatus();
      loadLeads();
    }
  };

  const stopBatch = async () => {
    try {
      const p = await cancelBatch();
      setProgress(p);
    } catch (err) {
      setBatchMessage(describeSendError(err));
    }
  };

  const runDueFollowups = async () => {
    if (!window.confirm('Send the follow-ups that are due now? Replies are checked right before each one, and a lead that replied gets nothing.')) return;
    setFuBusy(true);
    setFuMessage('');
    try {
      await runFollowups();
      setFuMessage('Started. The result shows below when it finishes.');
      await loadLastRun();
    } catch (err) {
      setFuMessage(describeSendError(err));
    } finally {
      setFuBusy(false);
    }
  };

  const openOffTarget = async () => {
    setOff({ loading: true });
    try {
      const data = await offTargetPreview();
      setOff({ data, ticked: new Set() });
    } catch (err) {
      setOff({ error: errText(err) });
    }
  };
  const offRows = off?.data ? [
    ...(off.data.outreach || []).map((r) => ({ ...r, kind: 'outreach' })),
    ...(off.data.import || []).map((r) => ({ ...r, kind: 'import' })),
  ] : [];
  const toggleOff = (key) => setOff((o) => {
    const ticked = new Set(o.ticked);
    if (ticked.has(key)) ticked.delete(key); else ticked.add(key);
    return { ...o, ticked };
  });
  // Archives exactly the rows the owner ticked (D3: kept, never deleted).
  const confirmArchive = async () => {
    const ticked = off?.ticked || new Set();
    const items = offRows.filter((r) => ticked.has(`${r.kind}-${r.id}`))
      .map((r) => ({ kind: r.kind, id: r.id, reason: r.reason }));
    if (!items.length) return;
    if (!window.confirm(`Archive ${items.length} ticked lead${items.length === 1 ? '' : 's'} as off target? They are kept and can be unarchived.`)) return;
    setOff((o) => ({ ...o, busy: true }));
    try {
      const res = await archiveOffTarget(items);
      setOff((o) => ({ ...o, busy: false, ticked: new Set(), result: res }));
      loadLeads();
      const data = await offTargetPreview();
      setOff((o) => ({ ...o, data }));
    } catch (err) {
      setOff((o) => ({ ...o, busy: false, error: errText(err) }));
    }
  };

  // One lead at a time (each reads its website), so the owner sees progress.
  const lookupAll = async () => {
    const ids = (sheetResult?.added || []).map((a) => a.id);
    setLookupState({ done: 0, total: ids.length, foundHandle: 0, foundEmail: 0 });
    let foundHandle = 0;
    let foundEmail = 0;
    for (let i = 0; i < ids.length; i += 1) {
      try {
        const r = await lookupLead(ids[i]);
        if (r.found?.instagram_handle) foundHandle += 1;
        if (r.found?.email) foundEmail += 1;
      } catch { /* a lead with no website: skip it */ }
      setLookupState({ done: i + 1, total: ids.length, foundHandle, foundEmail });
    }
    loadLeads();
  };

  const uploadSheet = async (e) => {
    const file = e.target.files && e.target.files[0];
    e.target.value = '';
    if (!file) return;
    setSheetBusy(true);
    setSheetError('');
    setSheetResult(null);
    try {
      setSheetResult(await importSheet(file, geography || 'india'));
      loadLeads();
    } catch (err) {
      setSheetError(errText(err));
    } finally {
      setSheetBusy(false);
    }
  };

  const addLead = async (e) => {
    e.preventDefault();
    setAdding(true);
    setMessage('');
    try {
      const lead = await createLead({ ...add, source: 'manual' });
      setAdd({ company: '', email: '', instagram_handle: '', geography: add.geography });
      await loadLeads();
      setOpenId(lead.id);
    } catch (err) {
      setMessage(errText(err));
    } finally {
      setAdding(false);
    }
  };

  const run = lastRun?.result;
  const progressText = progress ? `${progress.sent || 0} sent, ${progress.failed || 0} failed, ${progress.skipped || 0} skipped, ${progress.pending || 0} waiting, of ${progress.total || 0}` : '';

  return (
    <div className="glass" style={{ padding: 24, display: 'flex', flexDirection: 'column', gap: 18 }}>
      <div>
        <h2 style={{ margin: 0, fontFamily: 'var(--display)', fontWeight: 600, fontSize: 30, color: 'var(--ink)' }}>
          <Megaphone size={22} style={{ verticalAlign: 'middle', marginRight: 8 }} />{(TAB_TITLES[tab] || TAB_TITLES.leads)[0]}
        </h2>
        <p style={{ color: '#4a5370', margin: '6px 0 0', fontSize: 14, maxWidth: '72ch', lineHeight: 1.5 }}>
          {(TAB_TITLES[tab] || TAB_TITLES.leads)[1]}
        </p>
        {tab === 'leads' && (
          <button type="button" onClick={() => setTourOpen(true)} style={{ ...btn('#475569'), marginTop: 10 }}>
            <HelpCircle size={14} /> How this page works
          </button>
        )}
      </div>

      {message && <div style={errorBox}>{message}</div>}

      <div role="tablist" aria-label="Outreach sections" style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
        {[['leads', 'Leads'], ['sent', 'Sent & follow-ups'], ['replies', unreadReplies ? `Replies (${unreadReplies} new)` : 'Replies'], ['analytics', 'Analytics']].map(([key, text]) => (
          <button key={key} type="button" role="tab" aria-selected={tab === key} onClick={() => setTab(key)}
            style={{ ...btn('#2563eb'), ...(tab === key ? { background: '#2563eb', color: '#fff' } : {}) }}>{text}</button>
        ))}
      </div>

      {tab !== 'leads' && progress?.running && (
        <div style={{ ...warnBox, display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', fontSize: 13 }}>
          <Loader2 size={14} className="spin" />
          <b>Sending ({label(geographies, progress.geography)}):</b> {progressText}
          <button type="button" style={btn('#dc2626')} onClick={stopBatch}><X size={13} /> Stop</button>
        </div>
      )}

      {tab === 'sent' && <SentPanel onOpenLead={setOpenId} />}
      {tab === 'replies' && <RepliesPanel onUnreadChange={onUnreadChange} />}
      {tab === 'analytics' && <AnalyticsTable />}

      {tab === 'leads' && (<>

      <HowItWorks />

      <ProgressStrip counts={counts} active={group} onPick={setGroup} focusKey={focusKey} />

      {leads.length > 0 && <p style={{ margin: 0, color: '#4a5370', fontSize: 14.5, lineHeight: 1.5 }} aria-live="polite">
        {counts.review > 0 ? `${counts.review} lead${counts.review === 1 ? ' has its' : 's have their'} emails ready. Read them, then send.`
            : counts.check > 0 ? `${counts.check} lead${counts.check === 1 ? ' needs' : 's need'} an audit or its emails made. Open one and follow the big button.`
              : counts.find > 0 ? `${counts.find} lead${counts.find === 1 ? ' needs its' : 's need their'} Instagram page found. Open one to add it.`
                : 'Nothing needs you right now. Sent leads wait for a reply; follow-ups go by themselves.'}
        {group && <> Showing only one step. <button type="button" onClick={() => setGroup('')} style={{ background: 'none', border: 'none', padding: 0, color: '#1d4ed8', textDecoration: 'underline', cursor: 'pointer', font: 'inherit' }}>Show every lead</button></>}
      </p>}

      {(queuedAll.length > 0 || progress?.running || progress?.batch_id) && (
        <SendCard sending={sending} geographies={geographies} geography={geography} onGeography={chooseGeography} countries={sendCountries}
          queuedInGeography={queuedInGeography} batchCount={batchLeads.length} sendsLeft={sendsLeft} withinCap={withinCap}
          canSend={canSendBatch} starting={starting} batchRunning={batchRunning} prepLocked={prepLocked}
          onSelectAll={() => setSelected(new Set(queuedInGeography.slice(0, Math.max(sendsLeft, 0)).map((l) => l.id)))}
          onClear={() => setSelected(new Set())} onSend={sendBatch}
          message={batchMessage ? <div style={errorBox}>{batchMessage}</div> : null}>
          {progress && (progress.running || progress.batch_id) && (
            <div style={progress.running ? warnBox : card}>
              <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', fontSize: 13 }}>
                {progress.running && <Loader2 size={14} className="spin" />}
                <b>{progress.running ? 'Sending' : 'Last send group'} ({label(geographies, progress.geography)}):</b> {progressText}
                {progress.running && progress.current && <span>now {progress.current}</span>}
                {progress.running && progress.next_send_at && <span>next send about {fmtTime(progress.next_send_at)}</span>}
                {progress.running && <button type="button" style={btn('#dc2626')} onClick={stopBatch}><X size={13} /> Stop</button>}
              </div>
              {progress.message && <div style={{ fontSize: 12, marginTop: 6 }}>{progress.message}</div>}
              {(progress.check_delivery || []).length > 0 && (
                <div style={{ fontSize: 12, marginTop: 6 }}>
                  Check if it went out for lead {progress.check_delivery.join(', ')}: open it under Needs attention.
                </div>
              )}
            </div>
          )}
        </SendCard>
      )}

      <details open={moreOpen} onToggle={(e) => setMoreOpen(e.currentTarget.open)} style={{ ...card, background: '#fff', padding: '10px 14px' }}>
        <summary style={{ cursor: 'pointer', fontWeight: 700, fontSize: 14, color: 'var(--ink, #1b2236)' }}>More filters and tools</summary>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginTop: 10 }}>
          {[['', 'All leads', counts.all], ...SIDE_GROUPS.map((g) => [g.key, g.label, counts[g.key]]), ['archived', 'Archived', counts.archived]].map(([key, text, n]) => (
            <button key={key || 'all'} type="button" aria-pressed={group === key} onClick={() => setGroup(key)}
              style={{
                padding: '6px 13px', borderRadius: 999, fontSize: 13, fontWeight: 600, cursor: 'pointer',
                border: `1px solid ${group === key ? '#1b2236' : '#94a3b8'}`,
                background: group === key ? '#1b2236' : '#fff', color: group === key ? '#fff' : '#334155',
              }}>
              {text} ({n || 0})
            </button>
          ))}
          <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13, color: '#334155' }}>
            Country
            <select style={input} value={listCountry} onChange={(e) => setListCountry(e.target.value)}>
              <option value="">All countries</option>
              {Object.entries(geographies).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </label>
          <span style={{ flex: 1 }} />
          <button type="button" style={btn('#475569')} onClick={() => { loadLeads(); loadStatus(); loadFollowups(); loadLastRun(); loadProgress(); }}>
            <RefreshCw size={13} /> Refresh
          </button>
          <button type="button" style={btn('#0e7a5c', csvBusy)} disabled={csvBusy} onClick={async () => {
            setCsvBusy(true);
            try { await downloadLeadsCsv({ includeArchived: group === 'archived' }); }
            catch (err) { setMessage(`Could not download the spreadsheet: ${errText(err)}`); }
            finally { setCsvBusy(false); }
          }}>
            {csvBusy ? <Loader2 size={13} className="spin" /> : <Download size={13} />} Spreadsheet
          </button>
          <button type="button" style={btn('#9a4a00')} onClick={openOffTarget}><Archive size={13} /> Archive off target</button>
        </div>
      </details>

      <div data-tour="cards" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        {visible.map((l, idx) => (
          <LeadCard key={l.id} lead={l} meta={meta} sending={sending} first={idx === 0} countryName={label(geographies, l.geography)}
            selectable={selectable(l)} selected={selected.has(l.id)} disabled={batchRunning} onToggle={() => toggle(l.id)}
            onOpen={() => setOpenId(l.id)} />
        ))}
        {visible.length === 0 && (
          <p style={{ textAlign: 'center', color: '#4a5370', padding: 24, margin: 0, fontSize: 15, lineHeight: 1.6 }}>
            {leads.length === 0
              ? <>No leads yet. Go to <b>Find leads</b> in the menu, or add one by hand below.</>
              : group ? <>No leads in this step. <button type="button" onClick={() => setGroup('')} style={{ background: 'none', border: 'none', padding: 0, color: '#1d4ed8', textDecoration: 'underline', cursor: 'pointer', font: 'inherit' }}>Show every lead</button></>
                : <>No leads match. Change the country in More filters.</>}
          </p>
        )}
      </div>

      <div style={{ ...card, display: 'flex', flexDirection: 'column', gap: 8 }}>
        <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
          <b style={{ fontSize: 13 }}>Add from a spreadsheet</b>
          <span style={{ fontSize: 12.5, color: '#4a5370', flex: '1 1 260px' }}>
            Pick an Excel (.xlsx) or .csv file. It needs a <b>Company</b> column; <b>Website</b>, Email, Instagram and Country are optional.
            Companies already in your list are skipped. Nothing is audited or sent.
          </span>
          <input ref={sheetInput} type="file" accept=".xlsx,.csv" onChange={uploadSheet} style={{ display: 'none' }} aria-label="Spreadsheet file" />
          <button type="button" style={btn('#0e7a5c', sheetBusy)} disabled={sheetBusy} onClick={() => sheetInput.current && sheetInput.current.click()}>
            {sheetBusy ? <Loader2 size={13} className="spin" /> : <Upload size={13} />} Choose a spreadsheet
          </button>
        </div>
        {sheetError && <div style={errorBox}>{sheetError}</div>}
        {sheetResult && (
          <div style={okBox} role="status">
            Added {sheetResult.added.length} of {sheetResult.rows_read} companies.
            {sheetResult.added.length > 0 && (
              <div style={{ margin: '8px 0', display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
                <button type="button" style={btn('#0e7a5c', !!lookupState && lookupState.done < lookupState.total)}
                  disabled={!!lookupState && lookupState.done < lookupState.total} onClick={lookupAll}>
                  {lookupState && lookupState.done < lookupState.total ? <Loader2 size={13} className="spin" /> : <Search size={13} />}
                  {' '}Find Instagram and email from their websites
                </button>
                {lookupState && (
                  <span style={{ fontSize: 13 }}>
                    {lookupState.done} of {lookupState.total} checked: found {lookupState.foundHandle} Instagram page{lookupState.foundHandle === 1 ? '' : 's'} and {lookupState.foundEmail} email{lookupState.foundEmail === 1 ? '' : 's'}.
                    {lookupState.done === lookupState.total && ' Leads with an Instagram page are now ready to audit.'}
                  </span>
                )}
              </div>
            )}
            {sheetResult.skipped.length > 0 && (
              <ul style={{ margin: '6px 0 0', paddingLeft: 18, fontSize: 12.5 }}>
                {sheetResult.skipped.map((s, i) => <li key={i}>{s.company}: {s.reason}</li>)}
              </ul>
            )}
          </div>
        )}
      </div>

      <form onSubmit={addLead} style={{ ...card, display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        <b style={{ fontSize: 13 }}>Add a lead by hand</b>
        <input style={{ ...input, flex: '1 1 140px' }} placeholder="Company" value={add.company} onChange={(e) => setAdd({ ...add, company: e.target.value })} />
        <input style={{ ...input, flex: '1 1 160px' }} placeholder="Email" value={add.email} onChange={(e) => setAdd({ ...add, email: e.target.value })} />
        <input style={{ ...input, flex: '1 1 140px' }} placeholder="Instagram handle" value={add.instagram_handle} onChange={(e) => setAdd({ ...add, instagram_handle: e.target.value })} />
        <select style={input} value={add.geography} onChange={(e) => setAdd({ ...add, geography: e.target.value })}>
          {Object.entries(geographies).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <button type="submit" style={btn('#2563eb', adding || !(add.company.trim() || add.email.trim() || add.instagram_handle.trim()))}
          disabled={adding || !(add.company.trim() || add.email.trim() || add.instagram_handle.trim())}>
          {adding ? <Loader2 size={13} className="spin" /> : <Plus size={13} />} Add
        </button>
      </form>

      <div style={{ ...card, display: 'flex', flexDirection: 'column', gap: 8 }}>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <b style={{ fontSize: 14 }}><Clock size={15} style={{ verticalAlign: 'middle', marginRight: 6 }} />Follow-ups due</b>
          <span style={{ fontSize: 12, color: '#64748b' }}>
            The one follow-up (with the PDF) goes from 10:00 India time on day 4 until the end of day 5, on weekdays between
            09:00 and 19:00, and only if they have not replied. The app sends them by itself at 10:30 and 15:30; this button
            sends the due ones now. If the window passes, the lead is finished (Inactive).
          </span>
          <button type="button" style={{ ...btn('#7c3aed', fuBusy || fuRunning || fu.running), marginLeft: 'auto' }}
            disabled={fuBusy || fuRunning || fu.running || prepLocked} onClick={runDueFollowups}>
            {(fuBusy || fuRunning) ? <Loader2 size={13} className="spin" /> : <Send size={13} />} Send due follow-ups now
          </button>
        </div>
        {fuMessage && <div style={{ fontSize: 12, color: '#475569' }}>{fuMessage}</div>}
        {(fu.followups || []).length === 0 ? (
          <div style={{ fontSize: 12, color: '#64748b' }}>No lead is waiting for a follow-up.</div>
        ) : (
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
            <tbody>
              {fu.followups.map((r) => (
                <tr key={r.id} style={{ borderBottom: '1px solid #f1f5f9', cursor: 'pointer' }} onClick={() => setOpenId(r.id)}
                  tabIndex={0} aria-label={`Open ${r.company || r.email || `lead ${r.id}`}`} onKeyDown={(e) => onRowKey(e, () => setOpenId(r.id))}>
                  <td style={{ padding: 6, fontWeight: 600 }}>{r.company || r.instagram_handle || r.email}</td>
                  <td style={{ padding: 6, color: '#475569' }}>{r.email}</td>
                  <td style={{ padding: 6 }}>{r.status_label}</td>
                  <td style={{ padding: 6, color: r.due ? '#059669' : '#64748b' }}>{r.due ? 'Due now' : `Due ${fmtTime(r.touch2_due_at)}`}</td>
                  <td style={{ padding: 6, color: r.past_window ? '#dc2626' : '#64748b' }}>
                    {r.past_window ? 'Too late now: it will be marked finished on the next run' : `Last day ${r.abandon_after || ''}`}
                  </td>
                  <td style={{ padding: 6, color: '#b45309' }}>{r.last_error}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {run && (
          <div style={{ fontSize: 12, color: '#475569', borderTop: '1px solid #e2e8f0', paddingTop: 6 }}>
            <b>Last run</b> {fmtTime(run.started_at)}{fuRunning ? ' (still running)' : ''}:{' '}
            {run.skipped ? (SKIP_TEXT[run.skipped] || `Skipped: ${run.skipped}.`) : (
              `${(run.sent || []).length} sent, ${(run.stopped || []).length} stopped by a reply, bounce or opt out, `
              + `${(run.inactive || []).length} made inactive, ${(run.failed || []).length} failed, `
              + `${(run.deferred || []).length} left for the next run, ${(run.check_delivery || []).length} need a delivery check.`
            )}
            {run.stop && <span> Stopped early: {SKIP_TEXT[run.stop] ? SKIP_TEXT[run.stop].replace('Skipped: ', '') : run.stop}.</span>}
            {run.reason && <span> {run.reason}</span>}
          </div>
        )}
      </div>

      {off && (
        <DialogFrame label="Archive off target leads" onClose={() => { if (!off.busy) setOff(null); }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <h3 style={{ margin: 0 }}>Archive off target leads</h3>
              <button type="button" title="Close" style={{ background: 'transparent', border: 'none', cursor: 'pointer', color: '#64748b' }} onClick={() => setOff(null)}><X size={18} /></button>
            </div>
            <div style={{ fontSize: 12, color: '#64748b' }}>
              These look like B2B manufacturers, agriculture, textile exporters or IT services. Nothing is archived until you tick
              a lead and confirm. Archived leads are kept and can be unarchived.
            </div>
            {off.loading && <div><Loader2 size={14} className="spin" /> Looking...</div>}
            {off.error && <div style={errorBox}>{off.error}</div>}
            {off.result && (
              <div style={okBox}>
                Archived {(off.result.archived || []).length}
                {(off.result.skipped || []).length > 0 && `, skipped ${off.result.skipped.length} (already archived or gone)`}.
              </div>
            )}
            {off.data && offRows.length === 0 && <div style={{ fontSize: 13 }}>No off target leads found.</div>}
            {offRows.length > 0 && (
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
                <thead>
                  <tr style={{ color: '#64748b', textAlign: 'left' }}>
                    <th style={{ padding: 6 }} /><th style={{ padding: 6 }}>Lead</th><th style={{ padding: 6 }}>Industry</th>
                    <th style={{ padding: 6 }}>Matched</th><th style={{ padding: 6 }}>Reason</th>
                  </tr>
                </thead>
                <tbody>
                  {offRows.map((r) => {
                    const key = `${r.kind}-${r.id}`;
                    return (
                      <tr key={key} style={{ borderTop: '1px solid #f1f5f9' }}>
                        <td style={{ padding: 6 }}><input type="checkbox" checked={off.ticked?.has(key) || false} onChange={() => toggleOff(key)} disabled={off.busy} /></td>
                        <td style={{ padding: 6 }}>{r.name || `#${r.id}`} <span style={{ color: '#94a3b8' }}>({r.kind === 'import' ? 'Import' : 'Outreach'}, {r.status})</span></td>
                        <td style={{ padding: 6, color: '#475569' }}>{r.industry}</td>
                        <td style={{ padding: 6 }}><b>"{r.matched}"</b> <span style={{ color: '#94a3b8' }}>in the {r.field === 'organization' ? 'company name' : 'industry'}</span></td>
                        <td style={{ padding: 6 }}>{label(meta?.archive_reasons, r.reason)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
            {offRows.length > 0 && (
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" style={solidBtn('#b45309', off.busy || !off.ticked?.size)} disabled={off.busy || !off.ticked?.size} onClick={confirmArchive}>
                  {off.busy ? <Loader2 size={13} className="spin" /> : <Archive size={13} />} Archive {off.ticked?.size || 0} ticked
                </button>
              </div>
            )}
        </DialogFrame>
      )}

      </>)}

      {tab === 'leads' && <Tour open={tourOpen} onClose={() => setTourOpen(false)} />}

      {openId && (
        <OutreachLeadDrawer key={openId} leadId={openId} meta={meta} onClose={() => setOpenId(null)}
          onChanged={() => { loadLeads(); loadFollowups(); }}
          onChooseForSend={(l) => { setGeography(l.geography); setSelected(new Set([l.id])); setBatchMessage(''); setOpenId(null); }}
          onOpenReplies={() => { setOpenId(null); setTab('replies'); }} />
      )}
    </div>
  );
}

// "How this works": the five steps, open the first time, then remembered
// per browser (a convenience only; it works without storage).
function HowItWorks() {
  const [open, setOpen] = useState(() => {
    try { return localStorage.getItem('outreach.howItWorks.v2') === 'open'; } catch { return false; }
  });
  const toggle = (value) => {
    setOpen(value);
    try { localStorage.setItem('outreach.howItWorks.v2', value ? 'open' : 'closed'); } catch { /* storage blocked */ }
  };
  return (
    <details open={open} onToggle={(e) => toggle(e.currentTarget.open)} style={{ ...card, background: '#fff' }}>
      <summary style={{ cursor: 'pointer', fontWeight: 700, fontSize: 14, color: 'var(--ink, #1b2236)' }}>
        How this works: from a lead to a reply in 5 steps
      </summary>
      <ol style={{ listStyle: 'none', margin: '12px 0 0', padding: 0, display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: 10 }}>
        {HOW_IT_WORKS.map(([title, text], i) => (
          <li key={title} style={{ border: '1px solid var(--line, #dfe3ec)', borderRadius: 10, padding: 10, display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span style={{ display: 'flex', gap: 8, alignItems: 'center', fontWeight: 700, color: 'var(--ink, #1b2236)', fontSize: 13.5 }}>
              <span style={{ width: 22, height: 22, borderRadius: 999, background: 'var(--ink, #1b2236)', color: '#fff', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', fontSize: 12 }}>{i + 1}</span>
              {title}
            </span>
            <span style={{ color: 'var(--ink-soft, #4a5370)', fontSize: 12.5, lineHeight: 1.45 }}>{text}</span>
          </li>
        ))}
      </ol>
      <p style={{ margin: '10px 0 0', color: 'var(--ink-soft, #4a5370)', fontSize: 12.5 }}>
        Day 1 means the first email; day 4 means the follow-up 4 days later, sent only if there is no reply. Click any lead to see
        exactly where it is and what to do next.
      </p>
    </details>
  );
}

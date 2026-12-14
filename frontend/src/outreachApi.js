// Calls to the /api/outreach routes (outreach/service.py, runner.py,
// sequence.py). axios carries the X-API-Key default set in App.jsx, so the
// screenshot and PDF fetches below are authenticated too (never a bare URL).
import axios from 'axios';
import { errDetail, errText } from './apiErrors';

const BASE = '/api/outreach';

export const SCREENSHOT_MAX_BYTES = 5 * 1024 * 1024;
export const SCREENSHOT_TYPES = ['image/png', 'image/jpeg'];

export const getMeta = () => axios.get(`${BASE}/meta`).then((r) => r.data);
export const sendingStatus = () => axios.get('/api/sending/status').then((r) => r.data);

export const listLeads = (params = {}) => axios.get(`${BASE}/leads`, { params }).then((r) => r.data.leads || []);
// { lead, blockers }: blockers are the reasons it cannot be queued today.
export const getLead = (id) => axios.get(`${BASE}/leads/${id}`).then((r) => r.data);
export const createLead = (payload) => axios.post(`${BASE}/leads`, payload).then((r) => r.data.lead);
// { created: [lead], skipped: [{ id, reason }] }
export const createFromImport = (ids) => axios.post(`${BASE}/leads/from-import`, { import_lead_ids: ids })
  .then((r) => r.data);
// { lead, unqueued }
// Add leads from an Excel (.xlsx) or .csv file; the file goes as the raw body.
export const importSheet = (file, geography = 'india') => axios.post(
  `${BASE}/leads/import-sheet`, file,
  { params: { filename: file.name, geography }, headers: { 'Content-Type': 'application/octet-stream' } },
).then((r) => r.data);

// Fill the lead's empty Instagram handle and email from its own website.
export const lookupLead = (id) => axios.post(`${BASE}/leads/${id}/lookup`).then((r) => r.data);

export const patchLead = (id, fields) => axios.patch(`${BASE}/leads/${id}`, fields).then((r) => r.data);
// Delete a lead that was never emailed (409 for one that was).
export const deleteLead = (id) => axios.delete(`${BASE}/leads/${id}`).then((r) => r.data);
export const archiveLead = (id, reason) => axios.post(`${BASE}/leads/${id}/archive`, { reason }).then((r) => r.data.lead);
export const unarchiveLead = (id) => axios.post(`${BASE}/leads/${id}/unarchive`).then((r) => r.data.lead);
export const queueLead = (id) => axios.post(`${BASE}/leads/${id}/queue`).then((r) => r.data.lead);
export const unqueueLead = (id) => axios.post(`${BASE}/leads/${id}/unqueue`).then((r) => r.data.lead);
// Owner triggered only. confirmNotSent comes from a box the owner ticks
// after checking History and the Sent folder; never set automatically.
export const retryLead = (id, confirmNotSent) => axios.post(`${BASE}/leads/${id}/retry`, { confirm_not_sent: !!confirmNotSent })
  .then((r) => r.data.lead);
// outcome 'sent' | 'not_sent'; 'not_sent' needs the typed text NOT SENT.
export const resolveDelivery = (id, outcome, confirmText = '') => axios.post(`${BASE}/leads/${id}/resolve-delivery`,
  { outcome, confirm_text: confirmText }).then((r) => r.data.lead);

// { manual, auto, effective }
export const getAudit = (id) => axios.get(`${BASE}/leads/${id}/audit`).then((r) => r.data);
// { audit, unqueued, lead: { id, status, score } }; 422 detail.problems lists every rule broken.
export const putAudit = (id, audit) => axios.put(`${BASE}/leads/${id}/audit`, audit).then((r) => r.data);

function readAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const text = String(reader.result || '');
      resolve(text.includes(',') ? text.slice(text.indexOf(',') + 1) : text);
    };
    reader.onerror = () => reject(new Error('Could not read the file.'));
    reader.readAsDataURL(file);
  });
}

// One PNG or JPEG (5 MB at most) for the lead's saved manual audit.
export async function uploadScreenshot(id, file, caption = '', finding = null) {
  if (!file) throw new Error('Choose a file first.');
  if (!SCREENSHOT_TYPES.includes(file.type)) throw new Error('Only PNG or JPEG screenshots are accepted.');
  if (file.size > SCREENSHOT_MAX_BYTES) throw new Error('The screenshot is over 5 MB.');
  const content_base64 = await readAsBase64(file);
  const body = { filename: file.name || '', caption: caption || '', content_base64 };
  if (finding) body.finding = Number(finding);
  const r = await axios.post(`${BASE}/leads/${id}/audit/screenshots`, body);
  return r.data.screenshot;
}

// An object URL for a stored screenshot; the caller revokes it.
export async function screenshotBlobUrl(id, name) {
  const r = await axios.get(`${BASE}/leads/${id}/audit/screenshots/${encodeURIComponent(name)}`, { responseType: 'blob' });
  return URL.createObjectURL(r.data);
}

// Remove one screenshot from the lead's audit (a queued lead goes back to draft). { deleted, unqueued }
export const deleteScreenshot = (id, name) => axios.delete(`${BASE}/leads/${id}/audit/screenshots/${encodeURIComponent(name)}`)
  .then((r) => r.data);

// An object URL for the stored client PDF (built when the lead was queued); the caller revokes it.
export async function pdfBlobUrl(id) {
  const r = await axios.get(`${BASE}/leads/${id}/pdf`, { responseType: 'blob' });
  return URL.createObjectURL(new Blob([r.data], { type: 'application/pdf' }));
}

// Audit with Claude (outreach/live_audit.py): { enabled, browser, problems, prep_lock, run }
export const liveAuditStatus = () => axios.get(`${BASE}/live-audit`).then((r) => r.data);
// { run }; 409 detail { code, message } says in plain words why it cannot start.
export const startLiveAudit = (id) => axios.post(`${BASE}/leads/${id}/live-audit`).then((r) => r.data.run);
// { run (this lead's run or null), progress: [{ time, step, text, shot? }] }
export const liveAuditFeed = (id) => axios.get(`${BASE}/leads/${id}/live-audit`).then((r) => r.data);
// Opens a Chrome window on Instagram's sign in page (the owner signs in themselves).
export const openInstagramLogin = () => axios.post(`${BASE}/live-audit/instagram-login`).then((r) => r.data);
export const stopLiveAudit = () => axios.post(`${BASE}/live-audit/stop`).then((r) => r.data.run);

export const startBatch = (ids) => axios.post(`${BASE}/batches`, { lead_ids: ids }).then((r) => r.data);
export const batchProgress = () => axios.get(`${BASE}/batches/progress`).then((r) => r.data);
export const cancelBatch = () => axios.post(`${BASE}/batches/cancel`).then((r) => r.data);

export const followups = () => axios.get(`${BASE}/followups`).then((r) => r.data);
export const runFollowups = () => axios.post(`${BASE}/followups/run`).then((r) => r.data);
export const followupsLastRun = () => axios.get(`${BASE}/followups/last-run`).then((r) => r.data);

// { import: [...], outreach: [...] }, each { id, name, industry, status, reason, matched, field }. Archives nothing.
export const offTargetPreview = () => axios.post(`${BASE}/archive-off-target`, { dry_run: true }).then((r) => r.data);
// items: [{ kind: 'import' | 'outreach', id, reason }], exactly the ones the owner ticked.
export const archiveOffTarget = (items) => axios.post(`${BASE}/archive-off-target`, { dry_run: false, items })
  .then((r) => r.data);

// Replies inbox (genuine replies only). { replies, total, limit, offset, unread, tags }
export const listSent = (params = {}) => axios.get(`${BASE}/sent`, { params }).then((r) => r.data);
export const listReplies =(params = {}) => axios.get(`${BASE}/replies`, { params }).then((r) => r.data);
// { reply, suppressed, leads_unsubscribed }; tag '' clears it.
export const tagReply = (id, tag) => axios.post(`${BASE}/replies/tag`, { id, tag }).then((r) => r.data);
export const markRepliesSeen = (ids) => axios.post(`${BASE}/replies/seen`, { ids }).then((r) => r.data);
// The navbar badge: polled once a minute, no more often (it is rate limited).
export const unreadReplyCount = () => axios.get(`${BASE}/replies/unread-count`).then((r) => r.data.unread || 0);
// { weeks: [...], open_tracking, positive_tags }, newest week first.
export const weeklyAnalytics = (weeks = 12) => axios.get(`${BASE}/analytics/weekly`, { params: { weeks } }).then((r) => r.data);

// A refused send, batch or retry as plain sentences: the server's own
// message (and its list of blockers), then what to do about it.
const SEND_ERROR_HINT = {
  sending_paused: 'Nothing was sent. Resume sending from the bar at the top (Show details) once the outreach mailbox is ready.',
  main_domain_sender: 'Nothing was sent. Cold email never goes from the main company domain.',
  outreach_sender_missing: 'Nothing was sent. Set up the outreach mailbox first.',
  outreach_not_ready: 'Nothing was sent. Finish setting up the outreach mailbox first.',
  weekly_cap: 'Send fewer leads, or wait for the Monday reset (or change the weekly cap in the banner).',
  daily_cap: 'Send fewer leads, or wait until tomorrow.',
  batch_running: 'Only one send group runs at a time: wait for it to finish or stop it.',
  mixed_geography: 'A send group is one country only.',
  not_queued: 'Refresh the list: only leads that are ready to send can be sent.',
  followups_running: 'Wait for the current run to finish.',
  confirm_not_sent: 'Tick the box once you have checked.',
};

export function describeSendError(err) {
  const status = err?.response?.status;
  const d = errDetail(err);
  const obj = d && typeof d === 'object' && !Array.isArray(d) ? d : null;
  const code = obj?.code || (status === 423 ? 'sending_paused' : '');
  let hint = SEND_ERROR_HINT[code] || '';
  if (!hint && status === 429) hint = 'Wait a minute, then try again.';
  const message = obj ? (obj.message || '') : errText(err);
  const blockers = Array.isArray(obj?.blockers) ? obj.blockers : [];
  const parts = [message, ...blockers, hint].filter(Boolean);
  return parts.join(' ') || 'Request failed.';
}

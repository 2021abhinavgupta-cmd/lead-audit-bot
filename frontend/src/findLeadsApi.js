// Find leads (outreach/prospect.py): start, watch and stop the one-button
// lead finder, plus the outreach CSV export. Uses the global axios headers
// (X-API-Key) set in App.jsx.
import axios from 'axios';

export const startFindLeads = (params) => axios.post('/api/find-leads/start', params).then((r) => r.data.job);
export const findLeadsStatus = () => axios.get('/api/find-leads/status').then((r) => r.data.job);
export const cancelFindLeads = () => axios.post('/api/find-leads/cancel').then((r) => r.data);
export const guessIndustry = (niche) => axios.get('/api/find-leads/guess-industry', { params: { niche } })
  .then((r) => r.data.industry);

// Downloads through axios so the API key header is sent (a plain link would not).
export async function downloadLeadsCsv({ includeArchived = false } = {}) {
  const res = await axios.get('/api/outreach/leads.csv', {
    params: { include_archived: includeArchived }, responseType: 'blob',
  });
  const disposition = res.headers?.['content-disposition'] || '';
  const match = disposition.match(/filename="([^"]+)"/);
  const name = match ? match[1] : 'outreach-leads.csv';
  const url = URL.createObjectURL(res.data);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// Shared look and small helpers for the Outreach tab components.
import { useEffect, useRef } from 'react';

export const LOCKED_STATUSES = ['sending_1', 'sent_1', 'sending_2', 'check_delivery'];

export const card = {
  padding: 16, background: 'rgba(148,163,184,0.08)', border: '1px solid rgba(148,163,184,0.3)', borderRadius: 12,
};
export const btn = (color = '#2563eb', disabled = false) => ({
  display: 'inline-flex', alignItems: 'center', gap: 6, padding: '7px 13px', borderRadius: 8,
  border: `1px solid ${color}`, background: 'transparent', color, cursor: disabled ? 'not-allowed' : 'pointer',
  opacity: disabled ? 0.45 : 1, fontSize: 13, fontWeight: 600,
});
export const solidBtn = (color = '#2563eb', disabled = false) => ({
  ...btn(color, disabled), background: color, color: '#fff',
});
export const input = {
  background: '#fff', border: '1px solid #cbd5e1', borderRadius: 8, color: '#0f172a', padding: '7px 10px',
  fontSize: 13, fontFamily: 'inherit',
};
export const darkInput = {
  background: 'rgba(15,23,42,0.6)', border: '1px solid rgba(255,255,255,0.18)', borderRadius: 8, color: '#e2e8f0',
  padding: '7px 10px', fontSize: 13, fontFamily: 'inherit',
};
export const errorBox = { ...card, borderColor: '#f87171', color: '#b91c1c', background: 'rgba(248,113,113,0.08)' };
export const warnBox = { ...card, borderColor: '#f59e0b', color: '#92400e', background: 'rgba(245,158,11,0.08)' };
export const okBox = { ...card, borderColor: '#10b981', color: '#065f46', background: 'rgba(16,185,129,0.08)' };

export const wordCount = (text) => String(text || '').trim().split(/\s+/).filter(Boolean).length;

// Times from the API: naive "YYYY-MM-DD HH:MM:SS" values are UTC (SQLite
// CURRENT_TIMESTAMP and the outreach store); ISO values carry their offset.
// Shown in India time, where the owner and the send windows are.
export function fmtTime(value) {
  if (!value) return '';
  let text = String(value).trim();
  if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(text)) text = `${text.replace(' ', 'T')}Z`;
  const when = new Date(text);
  if (Number.isNaN(when.getTime())) return String(value);
  return `${when.toLocaleString('en-IN', {
    timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
  })} IST`;
}

// Today in India time as YYYY-MM-DD (the audit date the backend checks).
export function todayIst() {
  return new Date().toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' });
}

// A modal dialog: focus moves into it on open and back to whatever had it
// on close; Escape closes it. Put the returned ref on the dialog element
// (with tabIndex={-1}, role="dialog" and aria-modal="true").
export function useDialog(onClose) {
  const ref = useRef(null);
  const closeRef = useRef(onClose);
  useEffect(() => { closeRef.current = onClose; }, [onClose]);
  useEffect(() => {
    const opener = document.activeElement;
    if (ref.current) ref.current.focus();
    const onKey = (e) => {
      if (e.key === 'Escape') { e.stopPropagation(); if (closeRef.current) closeRef.current(); }
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      if (opener && typeof opener.focus === 'function' && document.contains(opener)) opener.focus();
    };
  }, []);
  return ref;
}

// Enter or Space on a focused clickable row opens it (keys typed in a
// control inside the row, such as its checkbox, are left alone).
export function onRowKey(e, open) {
  if (e.target !== e.currentTarget) return;
  if (e.key === 'Enter' || e.key === ' ') {
    e.preventDefault();
    open();
  }
}

export function label(map, key) {
  if (!key) return '';
  return (map && map[key]) || key;
}

// The first-time tour is shown once per browser. Storage can be blocked
// (private window), so every access is wrapped: the tour then just shows again.
const TOUR_KEY = 'outreach.tourDone.v1';
export function tourSeen() {
  try { return localStorage.getItem(TOUR_KEY) === '1'; } catch { return false; }
}
export function markTourSeen() {
  try { localStorage.setItem(TOUR_KEY, '1'); } catch { /* storage blocked */ }
}

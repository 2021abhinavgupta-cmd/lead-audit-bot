import { useState } from 'react';
import {
  ChevronDown, ChevronRight, HelpCircle, Globe, Sprout, MessageCircle, Layers, FileSpreadsheet, FileEdit, Clock,
  LayoutDashboard,
} from 'lucide-react';

// The four steps of the outreach flow (docs/outreach-brief.md), in order.
// Numbered because they are a real sequence: find, review and send, answer
// replies, read the weekly results.
const STEPS = [
  { view: 'find', label: 'Find leads', hint: 'Search, read Instagram, score' },
  { view: 'outreach', label: 'Review & send', hint: 'Check audits, queue, send' },
  { view: 'replies', label: 'Replies', hint: 'Tag who answered' },
  { view: 'results', label: 'Results', hint: 'Weekly reply rate' },
];

// Every older screen, unchanged, one click away.
const TOOLS = [
  { view: 'home', label: 'Website audits', icon: Globe },
  { view: 'social', label: 'Social audit', icon: MessageCircle },
  { view: 'fullaudit', label: 'Full audit (site + Instagram)', icon: Layers },
  { view: 'import', label: 'CSV import', icon: FileSpreadsheet },
  { view: 'agriculture', label: 'Agriculture', icon: Sprout },
  { view: 'drafts', label: 'Drafts', icon: FileEdit },
  { view: 'history', label: 'Sent history', icon: Clock },
  { view: 'cost', label: 'Costs', icon: LayoutDashboard },
];

export default function Sidebar({ currentView, onNavigate, unreadReplies = 0, totalCost = 0, onHelp, helpOpen }) {
  const inTools = TOOLS.some((t) => t.view === currentView);
  const [moreOpen, setMoreOpen] = useState(inTools);
  const showTools = moreOpen || inTools;

  return (
    <aside className="shell-side" aria-label="Main">
      <div className="shell-brand">MMGA <small>Lead finder</small></div>

      <nav aria-label="Outreach steps">
        <ol className="shell-steps">
          {STEPS.map((step, i) => (
            <li key={step.view}>
              <button type="button" className="shell-step" onClick={() => onNavigate(step.view)}
                aria-current={currentView === step.view ? 'page' : undefined}>
                <span className="shell-step-num" aria-hidden="true">{i + 1}</span>
                <span>
                  {step.label}
                  <span className="shell-step-hint">{step.hint}</span>
                </span>
                {step.view === 'replies' && unreadReplies > 0 && (
                  <span className="shell-badge" aria-label={`${unreadReplies} unread`}>
                    {unreadReplies > 99 ? '99+' : unreadReplies}
                  </span>
                )}
              </button>
            </li>
          ))}
        </ol>
      </nav>

      <div className="shell-more">
        <button type="button" className="shell-more-toggle" aria-expanded={showTools}
          onClick={() => setMoreOpen((v) => !v)} disabled={inTools}>
          More tools
          {showTools ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
        </button>
        {showTools && (
          <ul className="shell-tools">
            {TOOLS.map(({ view, label, icon: Icon }) => (
              <li key={view}>
                <button type="button" className="shell-tool" onClick={() => onNavigate(view)}
                  aria-current={currentView === view ? 'page' : undefined}>
                  <Icon size={15} aria-hidden="true" />
                  {label}
                  {view === 'cost' && <span className="shell-tool-meta">${Number(totalCost || 0).toFixed(2)}</span>}
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="shell-foot">
        <button type="button" className="shell-help" onClick={onHelp} aria-expanded={!!helpOpen}>
          <HelpCircle size={15} /> How this page works
        </button>
      </div>
    </aside>
  );
}

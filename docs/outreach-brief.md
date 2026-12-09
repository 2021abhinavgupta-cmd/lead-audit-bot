# Lead Audit AI: Fix & Rebuild Brief (PRIMARY SPEC)

> **Status: this is the main, binding brief for the outreach side of this project.**
> Prepared by Kshitij Gupta, MMGA Agency, November 2026, for the developer/technical team.
> Where any older doc, spec or CLAUDE.md note conflicts with this brief, this brief wins,
> except for the owner decisions recorded at the bottom (D1 to D5), which refine it.

---

## 01 Current mistakes (in order of severity)

The platform is working technically but not converting.

**M-01 Wrong sending domain, using the main company email.**
Cold outreach is being sent from the primary MMGA domain. If emails bounce or get marked as spam, it damages the domain reputation that client communication depends on.
*Fix:* set up a separate outreach domain (e.g. `hello.mmga.in` or `outreach-mmga.com`). Configure SPF, DKIM, DMARC on that domain. All cold sends must go from this domain only.

**M-02 Wrong target industries, B2B manufacturers instead of D2C/consumer brands.**
The lead list is dominated by agriculture, textile and B2B manufacturers who do not buy social media marketing services. MMGA's proof of work is in consumer brands.
*Fix:* change target industry filters to the approved list (section 03).

**M-03 Wrong email hook, talking about website accessibility.**
D2C founders do not care about accessibility scores; they care about revenue from Instagram, follower growth and engagement.
*Fix:* replace website audit logic with Instagram audit logic. The hook is one specific Instagram observation: a revenue opportunity, a content gap, or a comparison with a competitor.

**M-04 The ask is too hard, jumping straight to "book a call".**
The first email should only ask for permission to send more. Getting a reply is the goal.
*Fix:* micro-ask CTA: "Want me to send you what I found on your page?" or "Happy to send a quick 2-minute breakdown, want it?"

**M-05 Volume over quality, 300+ leads per batch, zero personalization.**
For a boutique agency selling high-value retainers, 20 to 30 researched leads per week outperform 300 generic ones.
*Fix:* hard cap of 30 sends per week from one domain. Each email must have at least one personalized variable from the target's Instagram or LinkedIn. No batching without custom variables populated.

**M-06 IMAP not connected, no reply tracking.**
Replies are not tracked or logged, so hot leads are lost.
*Fix:* connect IMAP for the outreach domain. Log inbound replies with timestamp, lead ID and content. Surface them in a "Replies" view with status tags (Hot / Interested / Not Now / Unsubscribe). Most urgent technical fix.

## 02 Required changes

- **Outreach domain setup:** dedicated cold email domain separate from `mmga.agency`; SPF, DKIM, DMARC; warm up over 2 to 3 weeks before full sends; selectable as sender in the platform settings.
- **IMAP connection and Reply dashboard:** Replies section with sender name, company, reply snippet, timestamp and a manual status tag (Hot / Follow-up / Not Now / Unsubscribe). Notification (email or in-app) when a reply arrives.
- **Instagram audit as the core hook:** read the target's Instagram handle and populate follower count, average engagement rate, last post date, posting frequency, and whether they run ads. These are the personalization variables.
- **Email template engine with mandatory custom variables:** at minimum `{{brand_observation}}` (a hand-written specific note) and `{{instagram_stat}}` (pulled automatically). Block send if these are empty.
- **Industry filter and lead scoring:** score 1 to 5 from: has Instagram; 5K to 500K followers (sweet spot); posts regularly; sells direct to consumer; revenue visible (funded / known brand). Only send to 4+.
- **2-touch sequence with hard cap:** Day 1 (initial) + Day 4 to 5 (one follow-up only). After 2 touches with no reply the lead becomes "Inactive". Remove 5 and 7 email drips. Hard cap 30 sends/week/domain with a visual warning at 25.
- **Geography tag on leads:** India / UAE-Dubai / UK-Singapore / Other. Never mix geographies in one batch. India and UAE copy variants.
- **Basic analytics view:** per week: emails sent, open rate (if trackable), reply rate, positive reply rate, meetings booked. No vanity metrics.

## 03 Target industries and contacts

MMGA sells social media marketing and digital growth. Targets sell to end consumers, have an Instagram presence and would benefit from better content and ads.

| Industry | Why it works | Geography | Priority |
|---|---|---|---|
| D2C e-commerce (fashion, lifestyle, food, beauty, supplements) | Live and die by Instagram; direct need for content, ads, growth; fast founder decisions | India (PAN), UAE | Priority 1 |
| Healthcare & aesthetics (clinics, dermatology, dental, wellness) | High ticket, strong Instagram presence, most underspend on social | Mumbai, Delhi, Pune, Bangalore | Priority 1 |
| Real estate (residential developers, luxury projects, co-living) | High spend, visual product, need for reels and lead gen ads | Tier 1 to 2 India cities | Priority 1 |
| Restaurants & F&B (premium, QSR, cloud kitchens) | Reels-driven; every restaurant needs consistent content | Mumbai, Delhi, Bangalore | Priority 2 |
| EdTech & coaching (personal brands, institutes) | Founder-led brands need personal brand content | India (online) | Priority 2 |
| UAE D2C & lifestyle brands | Higher ticket, founder-run, underserved; about 20% of outreach | Dubai, Abu Dhabi | International |
| UK/Singapore Indian diaspora brands | Indian founders abroad trust India-based agencies; test 5 to 10 leads/month | London, Singapore | Test market |

**Who to contact by company size:**
- Revenue under ₹5 Cr: Founder / Co-founder, by email + LinkedIn DM.
- Revenue ₹5 to 50 Cr: Marketing head / CMO, email first, LinkedIn follow-up.
- Revenue over ₹50 Cr: LinkedIn only, no cold email (DM + warm intro).

**Do not target:** B2B manufacturers, agricultural companies, textile exporters, IT service companies, or any brand without a consumer Instagram presence.

## 04 Email copy framework

The goal of the first email is a reply, not a sale or a call.

1. **Subject:** "[Brand Name], one thing I noticed" (personal, no emojis, no "I can help you grow"). The brief's original uses a dash; this codebase forbids dashes in generated copy, so a comma is used.
2. **Opening:** one sentence max. Name them, say you looked at their Instagram/brand. No MMGA intro.
3. **The specific observation:** one real thing about their Instagram (content gap, engagement drop, missed ad opportunity). Specific to them, actual numbers or patterns.
4. **The revenue tie:** connect the observation to money (DMs, orders, site traffic). About their revenue, not MMGA's services.
5. **The proof point:** one line, one real client result. *(Disabled by owner decision D1 until a real result is supplied.)*
6. **The micro-ask:** "Want me to send you what I found?" One yes/no question. No call, no Calendly.

**Day 1 template (D2C India):**

> Subject: {{brand_name}}, one thing I noticed on your page
>
> Hi {{first_name}},
>
> Looked at {{brand_name}}'s Instagram earlier: {{brand_observation}}.
> [revenue tie, no invented numbers]
> [proof line only if a real result exists, D1]
> Happy to send you a quick breakdown of exactly what I noticed, want it?
>
> Kshitij
> MMGA Agency

**Follow-up (Day 4 to 5, only if no reply):**

> Subject: Re: {{brand_name}}, one thing I noticed on your page
>
> Hi {{first_name}},
>
> Just following up on this, sending over the breakdown regardless so it's useful either way.
> [attach or paste a 3 to 5 point Instagram audit specific to them]
> If you want to talk about fixing any of this, happy to connect.
>
> Kshitij

**Rules for all copy:** max 100 words per email; no ALL CAPS subjects; no "I hope this email finds you well"; no "We are a full-service digital agency"; never mention pricing in the first two touches; write like a person, not a company.

**UAE / international variation:** same structure; remove hyper-local Indian references; the ask and structure stay identical.

## 05 Technical checklist

**Infrastructure:** register a separate outreach domain (SPF, DKIM, DMARC; test with mail-tester.com); domain warm-up (5 to 10 sends/day for 2 weeks, ramp to 30/week); connect IMAP on the outreach domain and build a Replies inbox view.

**Lead management:** industry filter tags (D2C, Healthcare/Aesthetics, Real Estate, F&B, EdTech, UAE, International) on import and manual entry; geography field (India / UAE / International) routing copy variants; lead score 1 to 5, block sends for 1 to 3; Instagram handle required, otherwise "Needs Research".

**Email send logic:** block queue if `{{brand_observation}}` is empty; weekly cap 30 (warning at 25, reset Monday); 2-touch max, then "Inactive", no third email ever; a detected reply stops all automated touches and tags the lead "Replied - Manual".

**Analytics (minimal):** weekly table (week, sent, open rate if trackable, replies, positive replies, meetings booked); Replies inbox (lead, company, date, snippet, status tag: Hot / Follow-up / Not Now / Unsubscribe).

## 06 Build sequence

1. **Week 1, stop the bleeding:** pause all sends; register the outreach domain; DNS; IMAP; begin warm-up. No sends until the domain is verified clean.
2. **Week 2, fix the target list:** remove (archive, D3) B2B/agriculture/textile leads; add industry and geography fields; add 20 to 30 D2C/healthcare/real estate leads; score them; queue only 4 to 5.
3. **Week 2 to 3, fix copy and templates:** template engine with mandatory `{{brand_observation}}`; micro-ask CTA; 2-touch logic; weekly cap 30.
4. **Week 3 to 4, first real sends:** 10 to 15 fully personalized emails; monitor replies; no more sends until first batch data is in.
5. **Week 4+, optimize and scale:** tune subjects and observations from reply data; add the UAE lane; analytics dashboard; scale to 25 to 30/week only after a reply rate above 10% on the test batch.

---

## Owner decisions that refine this brief (2026-11-17)

- **D1 Proof:** no proof line and no "2 to 3x" or other benchmark/result claims in any email until the owner supplies a real, checkable result (a config setting, empty by default, used word for word).
- **D2 Length:** short Day 1 email (100 words max). Day 4 to 5 follow-up carries the breakdown as 3 to 5 numbered findings in the body (100 words max) AND attaches the long client-facing Instagram audit PDF (owner decided 2026-11-18: keep the PDF attached).
- **D6 Weekly cap:** not a hard 30. Owner-editable setting (default 30, range 1 to 500), warning at about 83% of the cap.
- **D7 Follow-up window:** touch 2 goes from 10:00 IST on day 4 through the end of day 5 (weekdays, 09:00 to 19:00 IST). If it cannot go by then, the lead becomes Inactive without it (owner decided 2026-11-18).
- **D8 AI switch:** a global switch turns off every paid AI API call; the outreach flow works without AI.
- **D3 Old leads:** archive, never delete. Off-target leads are marked "Archived: off target", excluded from sending and default lists; the Agriculture tab stays but is excluded from cold sends.
- **D4 Domain:** sending is paused (global switch, on by default) until the outreach domain's mailbox and IMAP are configured. Nothing goes out from mmga.agency.
- **D5 Audits:** quality over automation. For the weekly 20 to 30 leads the audit is done by hand by Claude (Opus) in a real browser (website + public Instagram, screenshots, measured numbers, the brand_observation). The automatic audit is only a first filter. The target operating model is a weekly scheduled Claude Code run on the always-on server laptop that prepares a batch for the owner's approval; the app sends.

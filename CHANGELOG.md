# Changelog

## [0.7.2] — 2026-12-09 — Demo deployment (branch `DEMO-LIVE`)
### Added
- `DEMO_MODE=true`: payment, voice-provider, minutes/credit and unexpected server errors show "This is a demo version
  of Kokila … contact business@manima.co.in or call the Kokila team on +91 93912 67369" instead of the raw error.
  Input errors (wrong password, invalid phone, amount too small) keep their own message. Webhooks, the public
  agent-tool API, lead intake and the voice engine keep exact errors, so a voice agent never reads a sales line to a caller.
- Orange demo banner on every page with the contact email and phone; `GET /api/v1/demo` reports demo mode.
- Forgot-password on a demo without SMTP shows the demo message instead of writing the reset link to the log.
### Changed
- In demo mode, production starts with Razorpay test keys (or none) and without SMTP. All other production checks
  (secrets, cookies, voice provider, Super Admin two-factor) still apply.

## [0.7.1] — 2026-12-09 — Razorpay operations
### Added
- Payment reconciliation every 10 minutes: pending orders are checked with Razorpay, captured ones activate as the
  webhook would (no double credit), unpaid orders expire after 3 days.
- Refunds: `refund.processed` webhook marks the payment and invoice (partially) refunded and removes the refunded
  share of credits, once per refund.
### Changed
- Production requires live Razorpay keys and the webhook secret at startup.

## [0.7.0] — 2026-12-08 — Account security
### Added
- **Two-factor login:** authenticator-app codes with 10 recovery codes (profile menu → Security). Login asks for the
  code after the password; codes can't be replayed; wrong codes count toward the account lock. In production, Super
  Admin pages require it.
- **Forgot password:** reset link by email, valid 30 minutes and once; resetting signs out every device. Without SMTP
  keys (development) the link is printed in the API log; production requires `SMTP_HOST` and a real `SMTP_FROM`.
### Changed
- Rate limiting fails closed (503) in production when Redis is unreachable; development still fails open.
- Sarvam `Kokila-runtime` version 4: callers hear the workspace's own greeting (`{{kokila_greeting}}`) in every
  language instead of a fixed intro; set `SARVAM_RUNTIME_APP_VERSION=4`.

## [0.6.3] — 2026-12-08 — Lead stage and requirement from Sarvam calls
### Added
- Sarvam runtime agent post-call fields (`outcome`, `customer_name`, `interest`, `budget`, `timeline`, `callback_at`,
  `sentiment`) sort each lead: the outcome sets the stage and score, the requirement lands in the lead's details, the
  name fills the contact, and `callback_at` becomes the next follow-up time. Documented in `SARVAM_GO_LIVE.md` (A3b).
### Fixed
- Variables Kokila sends the runtime agent (prompt, greeting, tool token) and internal `_` ids no longer end up in call
  details or lead qualification when Sarvam echoes them back.
## [0.6.2] — 2026-12-08 — White-label: workspaces only see Kokila
### Changed
- Voice-provider failures reach workspaces as Kokila-branded messages with a support reference (`ref KK-XXXXXX`);
  the vendor name and raw API body are logged server-side only. Covers test calls, ending a call, recordings,
  publishing, number setup, line updates, campaign attempts and the assistant's LLM errors. Vendor-side account
  problems (balance, keys, quota) read "Kokila calling is temporarily unavailable".
- Choosing an agent fills in its caller ID automatically (the number assigned to that agent, or the workspace's only
  callable number) on Voice testing, New campaign and Instant leads; it can still be changed.
- Workspace pages never name the voice vendor: agents and calls show "Kokila Voice" (or "Test mode"), and the voice
  testing, agents and onboarding copy no longer mentions a provider.

## [0.6.1] — 2026-12-07 — Sarvam outbound webhook fix
### Fixed
- Calls through Sarvam failed with `422 webhook_config.url: Field required` when `SARVAM_WEBHOOK_ID` was set. Kokila
  now always sends Sarvam its tokened webhook URL for outbound calls; `SARVAM_WEBHOOK_ID` is optional.

## [0.6.0] — 2026-12-04 — Sarvam behind Kokila
### Added
- `VOICE_PROVIDER=sarvam`: customers only ever use Kokila; Manima's Sarvam workspace carries the calls.
  - **Runtime agent:** one Manima-owned Sarvam agent speaks every Kokila agent. Each call gets the workspace's published
    prompt, greeting, language, tools and a signed call token as agent variables. Customers never see a Sarvam ID.
  - **Number store:** Super Admin stocks numbers (`/admin/numbers`); workspaces rent them in Kokila
    (`GET /phone-numbers/store`, `POST /phone-numbers/store/{id}/rent`, `POST /phone-numbers/{id}/release`). The first
    30 days are charged from credits. Kokila creates, pauses (no agent, overdue rent) and deletes the Sarvam inbound
    deployment itself. Typing in numbers is refused on this provider, and calls can only be placed from the
    workspace's own active numbers.
  - **Line context:** `POST /webhooks/sarvam/context` (platform tool key + per-line token) gives a line's Sarvam agent
    the renting workspace's agent at call start, or a polite closed-line message when out of credits or unassigned.
  - **Live tools:** `POST /webhooks/sarvam/tools/{tool}` (tool key + call token) captures leads, books, records opt-outs
    and requests a human for the right workspace, honouring the agent's allowed tools.
  - **Results:** `POST /webhooks/sarvam` (Sarvam signature or Kokila's URL token) updates calls, transcripts (spoken
    language + English), outcomes, leads, DNC, campaign retries and credits. `GET /calls/{id}/recording` streams the recording.
  - Super Admin → **Voice platform & numbers** page: setup status, webhook URL, tool key, the runtime agent to build,
    number stock and per-number line setup. Customers get **Get a number** / **Release** on Phone numbers.
  - `/ready` lists missing Sarvam settings; production refuses to start without them.
  - Guide: `docs/SARVAM_GO_LIVE.md`.
### Changed
- Publishing stores the reference returned by `update_agent`.
- Provider webhooks pass request headers and query to the provider to pick its credentials (`signature_from`).
- Agent tool calls from external agents share `run_external_tool` (public API and Sarvam).

## [0.5.2] — 2026-12-04 — Agent tools for external voice agents
### Added
- `POST /api/v1/public/tools/{tool}`: a Sarvam hosted agent (or any agent platform with HTTP tools) can capture leads,
  check availability, book appointments, record opt-outs and request a human in the API key's workspace.
### Changed
- Agent tool logic is shared between Kokila-carried calls and external agents (`run_tool`); `capture_lead` now returns `lead_id`,
  and `check_availability` no longer needs a known caller number.

## [0.5.1] — 2026-12-04 — Razorpay checkout fixes
### Fixed
- Checkout handles a closed payment window and `payment.failed`, and shows errors that happen after payment.
- Checkout needs only `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET`; the webhook secret is needed only by the webhook.
- `/billing/verify` confirms capture with Razorpay's API and activates credits or the plan immediately (webhook stays the backup; a payment is never credited twice).
- Wrong Razorpay keys return a clear `payment_provider_auth` error; orders under ₹1 are refused.

## [0.5.0] — 2026-12-03 — Kokila Voice (India engine)
### Added
- **Kokila Voice:** Kokila's own calling engine, selected with `VOICE_PROVIDER=kokila`, beside Retell.
  - Plivo (India data region) carries +91 calls; the new `voice` service runs each conversation with Pipecat,
    Sarvam speech-to-text (Saaras v4), an LLM (Sarvam or OpenAI) and Sarvam text-to-speech (Bulbul v3).
  - All seven languages, including Telugu and Malayalam.
  - Outbound (test calls, instant leads, campaigns) with Redis idempotency; inbound via the `kokila_voice` Plivo
    application, assigned automatically when a number is added.
  - Agent tools, end call, live transfer to a human, post-call summary/sentiment/fields, max call length.
  - Plivo Signature V3 on every callback; signed, expiring media-stream tokens; signed engine events through the
    existing webhook store.
  - `docker compose --profile voice`, Caddy `/ws/*` route, `/ready` lists missing engine settings.
  - Guide: `docs/KOKILA_VOICE_INDIA.md`.
### Changed
- Agent spec building moved to `app/agents/spec.py` (shared by publish and the voice service).
- Tool execution is shared by Retell tool webhooks and Kokila Voice (`run_tool`).

## [0.4.0] — 2026-12-01 — Outpero app parity
### Added
- **Credits & billing:** prepaid credit wallet beside plans.
  - Rates per voice tier: Rs 5/min standard, Rs 6.80/min premium.
  - Billed in 30-second blocks; unanswered and mock calls are free; inbound calls use credits.
  - Razorpay top-ups, credited only by the signed webhook, with GST invoices.
  - Statement with CSV export, spending by employee, and number rental (Rs 649/month) with overdue blocking.
  - Super Admin can edit rates and grant or adjust credits.
- **Home:** describe the job in plain language (voice input, 7 languages, natural speech, Instant/Bulk/Inbound), and an agent is drafted (LLM tool schema, or the nearest template, clearly labelled). Also a template gallery and a getting-started checklist.
- **Agents:** main job (instant/bulk/inbound), voice tier, natural-spoken style, and an editing API (PATCH).
- **Performance:**
  - connect rate, conversion, success rate, average length, leads, credits used;
  - calls over time, funnel, outcomes, by channel, busiest hours (IST);
  - filters for agent, channel, issues, minimum duration and test calls.
- **Leads & results:** counters (total, qualified, pending call-back, hot), search across captured info, filters, pipeline/list/cards/priority views, CSV export.
- **Conversations:** counters and CSV export (numbers masked for viewers; formula-injection safe).
- **Live calling activity pill:** on calls, talking, ringing, calls per minute, first calls, retries, and calls waiting for a result.
- **Incoming calls:** setup checklist, number→agent mapping, missed callers. Call-backs are answered by the agent that made the call (smart follow-ups).
- **Calling settings:** smart follow-ups toggle, default language, remembered callers with forget.
- **Developers:**
  - scoped API keys, stored as a hash only;
  - public API `/api/v1/public`: `GET /me`, `GET /agents`, `POST /calls` with `dry_run`, consent, `Idempotency-Key` and the same compliance gates, plus `GET /calls/{id}`;
  - API activity log (bodies never stored); quickstart snippets.
- Template: interiors & construction.
### Changed
- Calling Agent navigation is grouped: AI employees / Results / Calling / Workspace.
- Error responses carry an `x-kokila-error-code` header.

## [0.3.0] — 2026-12-01 — Outbound calling (Outpero parity)
### Added
- **Instant leads (speed-to-lead):** lead sources (website form, Meta Lead Ads, Google Sheets, webhook/Pabbly/n8n, custom API) with hashed per-source keys, public `POST /api/v1/intake/leads`, consent evidence capture, idempotent intake, always-on instant call queue dialled within seconds (Celery fast path + 15 s scheduler fallback), Meta Lead Ads webhook (verify token, `X-Hub-Signature-256`, Graph API fetch, encrypted secrets), `lead.received` event.
- **Dialer:** per-minute pacing, never-call-twice across campaigns (`dedupe_days`), "call me later" call-backs at the time the customer asked for (`callback_at`), auto-pause on consecutive carrier rejections, talk-time cap per campaign, live settings edits while running (`PATCH /campaigns/{id}`), live progress (called/remaining/ETA/outcome buckets).
- Returning-caller memory (name + last call summary) passed to the agent on inbound and outbound calls.
- Richer `call.ended` / `call.analyzed` webhook payloads (contact, campaign, summary, extracted fields).
- Languages: Tamil, Malayalam, Marathi added (Retell: ta-IN, mr-IN; Telugu/Malayalam shown as unsupported by Retell).
- Agent templates: loans & insurance, hospital appointments, car dealership, e-commerce orders, restaurant reservations, recruitment screening, coaching enquiry.
- UI: Instant leads page, live campaign dashboard with settings, new campaign pacing/dedupe/cap fields.
### Fixed
- An analysed outcome arriving after `call_ended` (e.g. callback requested) is now applied to the campaign contact; a late call-back reopens a finished campaign.

## [0.2.0] — 2026-11-27 — Unified platform
### Added
- Product-selection Overview after login; Calling Agent workspace (`/calling-agent`), Business Assistant (`/assistant`, business + personal modes), Integrations, Help.
- Capability licensing (KOK registry) enforced server-side; Super Admin products & features matrix.
- Kokila Connect: connector catalog, verified encrypted connections, ERPNext and Manima Hub adapters, governed metrics.
- Business Assistant backend: OpenAI/Anthropic adapters, tool loop, approvals, memory, reminders, notifications.
### Changed
- Login/sign-up land on `/overview`; old Calling Agent URLs redirect.
- Login accepts any stored email format; super-admin CLI validates deliverable emails.
### Fixed
- Local-date handling in quick reports and appointment availability (no UTC day shift).

## [0.1.0] — 2026-11-17
### Added
- FastAPI modular-monolith backend: auth (argon2, rotating refresh tokens), multi-tenant RBAC, agent builder with versions and knowledge base, Retell and mock voice providers, signed webhook ingestion with call state machine, agent tools, CRM (contacts, CSV import, consent, suppression, leads, tasks), consent-gated outbound campaigns with TRAI-aware controls and kill switches, appointments (internal + Google) with overlap protection and reconciliation, signed outbound webhooks/n8n via transactional outbox, Razorpay billing with webhook-only activation and GST invoices, analytics, super admin console, audit, retention and erasure.
- Alembic migrations (schema + trial plan seed).
- Celery workers and beat schedule.
- Next.js 16 web app covering all product screens.
- Dockerfiles, Compose (dev + production with Caddy HTTPS), backup/restore scripts, GitHub Actions CI.
- Documentation set under `docs/`.

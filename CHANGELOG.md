# Changelog

## [0.6.0] — 2026-12-04 — Sarvam hosted voice agents
### Added
- `VOICE_PROVIDER=sarvam`: Kokila stays the product and Sarvam's hosted voice agents carry the calls.
  - A Kokila agent links to a Sarvam agent (agent ID + version) in the agent builder; publishing without the link is refused.
  - Test calls, instant leads and campaigns dial through Sarvam's instant-outbound API with Kokila's consent, DNC, pacing
    and credit checks, caller memory passed as agent variables, and Redis idempotency (never rings twice).
  - `POST /api/v1/webhooks/sarvam` takes Sarvam's call results (outbound and inbound deployments): signed saved webhooks
    (`Sarvam-Signature`) or Kokila's tokened outbound URL. Calls, transcripts (spoken language + English), outcomes,
    summaries, extracted variables, leads, DNC, campaign retries and credits all update in Kokila.
  - `GET /api/v1/calls/{id}/recording` streams the recording from Sarvam (audited); the call page has a download button.
  - `/ready` lists missing Sarvam settings; production refuses to start without them; `python -m app.cli sarvam-webhook-url`.
  - Guide: `docs/SARVAM_GO_LIVE.md` (Sarvam keys, Exotel number, MCP server, webhook, Razorpay, pricing, compliance).
### Changed
- Publishing an agent stores the reference returned by `update_agent` (the linked Sarvam version can change).
- Provider webhooks pass request headers and query to the provider to pick its credentials (`signature_from`).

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

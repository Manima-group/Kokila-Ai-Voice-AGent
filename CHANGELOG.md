# Changelog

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

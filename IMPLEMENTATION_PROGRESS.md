# Implementation Progress

## Checkpoint — 9 Dec 2026 · Demo deployment (branch `DEMO-LIVE`, from `main-replica-latest` + Razorpay PR #24)
- `DEMO_MODE` setting, demo-aware error handlers (`app/core/errors.py`), demo message in `customer_error`, `GET /api/v1/demo`, demo banner and demo-aware frontend errors.
- Tests: `tests/test_demo_mode.py` (8). Full backend suite 178 passed; ruff clean; frontend typecheck, lint (1 pre-existing warning) and build pass.
- Live check with `DEMO_MODE=true` and no Razorpay keys: credit top-up returns the demo contact message; a too-small amount still returns the validation error; the Razorpay webhook keeps its exact error.
- Not verified here: a real Sarvam call and a real Razorpay payment on the demo server (need the user's keys and server).

## Checkpoint — 9 Dec 2026 · Razorpay operations (branch `razorpay-integration-replica-latest`, from `main-replica-latest`)
Checkout, verify and webhook already existed. Added: reconciliation of payments whose webhook never arrived
(Celery `kokila.reconcile_payments`, 10 min), refunds via `refund.processed`, production check for live keys.

| Check | Result |
|---|---|
| `pytest -q` (PostgreSQL 16, Redis 7) | 170 passed, 0 failed (7 new in `test_razorpay_operations.py`) |
| `ruff`, `mypy app`, `tsc --noEmit`, `npm run lint` | pass (1 known lint warning) |

Not verified: live Razorpay test-mode payment, refund and reconciliation against Razorpay's servers (needs keys).


## Checkpoint — 8 Dec 2026 (night) · account security (branch `feature/auth-hardening`, stacked on #18)
Built: TOTP two-factor login with recovery codes and Super Admin enforcement in production; password reset by email
(stdlib SMTP, dev log fallback, production config guard); rate limiter fails closed in production. Migration 0008.
In Sarvam (MCP): `Kokila-runtime` version 4 speaks `{{kokila_greeting}}` in all 12 languages (verified in the stored
config) and no longer asks the agent to state outcome variables.

| Check | Result |
|---|---|
| `pytest -q` (PostgreSQL 16, Redis 7; migrations up→down→up) | 161 passed, 0 failed (8 new in `test_auth_hardening.py`) |
| TOTP | RFC 6238 test vectors at T=59, 1111111109, 1234567890 match |
| `ruff`, `mypy app`, `tsc --noEmit`, `npm run lint` | pass (1 known lint warning) |

Not verified: a real email through SMTP (no keys yet); the screens in a browser; a live call on runtime version 4.


## Checkpoint — 8 Dec 2026 · lead stage and requirement from Sarvam (branch `feature/lead-outcome-from-sarvam`)
Sarvam's `Kokila-runtime` agent extracted only `call_summary`, so calls arrived without an outcome or requirement and
leads were never sorted. Version 3 of the runtime agent (committed in Sarvam through its MCP server on 8 Dec) adds
post-call `outcome`, `customer_name`, `interest`, `budget`, `timeline`, `callback_at`, `sentiment`. Kokila now drops the
echoed input variables, applies `callback_at` to the follow-up and `customer_name` to the contact.

| Check | Result |
|---|---|
| `pytest -q` (PostgreSQL 16, Redis 7) | 151 passed, 0 failed (1 new) |
| `ruff check`, `ruff format --check`, `mypy app` | pass |

Pending: set `SARVAM_RUNTIME_APP_VERSION=3` and place a live call to confirm the fields arrive.
## Checkpoint — 8 Dec 2026 · white-label provider errors (branch `fix/white-label-provider-errors`)
Requirement: workspace users must only ever see Kokila, never the voice vendor. `customer_error()` in
`app/voice/base.py` turns any provider failure into a branded message plus a `KK-` reference and logs the detail.

| Check | Result |
|---|---|
| `pytest -q` (PostgreSQL 16, Redis 7) | 152 passed, 0 failed (2 new in `test_white_label.py`) |
| `ruff check`, `ruff format`, `mypy app` | pass |
| `tsc --noEmit`, `npm run lint` | pass (1 known warning) |

Known limits: API JSON still carries the internal `provider` field (not displayed); the greeting spoken on calls comes
from the Sarvam runtime agent's intro config, which is configured in Sarvam, not in this repo.


## Checkpoint — 7 Dec 2026 · Sarvam outbound webhook URL (branch `fix/sarvam-outbound-webhook-url`)
Root cause of `Sarvam API error 422: webhook_config.url: Field required`: with `SARVAM_WEBHOOK_ID` set, outbound calls
sent `{webhook_id, metadata}` without `url`. Outbound now always sends the tokened inline URL.

| Check | Result |
|---|---|
| `pytest -q` (PostgreSQL 16, Redis 7) | 150 passed, 0 failed (1 new regression test) |
| `ruff check`, `ruff format --check`, `mypy app` | pass |

Not verified: a live Sarvam call after the fix (needs the user's Sarvam connection and a public URL).


## Checkpoint — 4 Dec 2026 · agent tools for external voice agents (branch `feature/external-agent-tools`)
A Sarvam hosted agent's API tool (or any HTTP-tool agent platform) can write into a Kokila workspace through
`POST /api/v1/public/tools/{capture_lead|check_availability|book_appointment|record_opt_out|request_human_transfer}`,
authenticated by a `kk_live_` key (the key decides the workspace). Tool logic moved to a call-independent
`run_tool(ToolContext)`; Retell and Kokila Voice calls use the same path as before.

| Check | Result |
|---|---|
| `pytest -q` (PostgreSQL 16, Redis 7) | 134 passed, 0 failed (4 new in `test_external_agent_tools.py`) |
| `ruff check`, `ruff format --check`, `mypy app` | pass |

Not verified: a live request from Sarvam's servers (needs the user's Sarvam agent and a public Kokila URL).
Known limit: conversations carried by Sarvam create no Call record and are not billed in Kokila credits.


## Checkpoint — 1 Dec 2026 (night) · Outpero app parity (branch `feature/outpero-parity`)
Reference: the user's screenshots of app.outpero.com and the docs overview. The docs site renders client-side, so its full text could not be fetched.

Built on the existing modular monolith, with no architecture change:
- credit wallet;
- describe-a-job drafting;
- performance, leads, conversations and the live pill;
- incoming calls with call-back routing;
- smart follow-ups and remembered callers;
- developer API and keys;
- getting started;
- agent channel and voice tier.

| Check | Result |
|---|---|
| `pytest -q` (PostgreSQL 16, Redis 7; migrations up→down→up) | 99 passed, 0 failed (73 existing + 26 new) |
| `ruff format --check`, `ruff check`, `mypy app` | pass (109 files) |
| `npm run lint` / `tsc --noEmit` / `next build` | 0 errors (1 known warning) / pass / pass |
| Browser check (Playwright, local API + web, seeded 62 non-mock calls) | Home composer → drafted agent (Telugu) → created; Performance, Leads pipeline, Conversations, Credits & billing, Developers, Incoming calls, Calling settings, live pill; no page errors |
| HTTP check | public API: `/me` 200, `dry_run` reports a missing consent, a real call without consent returns 409 |

Not built (blocked or a decision needed):
- **OUT-13:** number purchase or KYC marketplace (needs a telecom partner).
- **OUT-25:** email alerts (need an email provider) and dark mode.
- **In-call balance cap:** not enforced with Retell; calls are charged after they end.


## Checkpoint — 1 Dec 2026 · outbound calling (branch `feature/outbound-calling`)
Reference: outpero.com feature set. Built and verified (mock voice provider):
- Instant leads: lead sources, intake API, Meta Lead Ads webhook, instant call queue.
- Dialer: pacing, never-call-twice, call-me-later call-backs, auto-pause on carrier rejections, talk-time cap, live edits while running, live progress.
- Returning-caller memory, richer outcome webhooks, 3 more languages, 7 more industry templates, Instant leads UI and live campaign dashboard.

| Check | Result |
|---|---|
| `pytest -q` (PostgreSQL 16, Redis 7; migrations up→down→up) | 73 passed, 0 failed (52 existing + 21 new) |
| `ruff format --check`, `ruff check`, `mypy app` | pass (97 files) |
| `npm run lint` / `tsc --noEmit` / `next build` | 0 errors (1 known warning) / pass / pass |
| Browser check (Playwright, local API + web) | login, campaign live progress + settings edit while running, Instant leads source/key/snippets/enquiry results, Meta source form; no page errors (one expected 401 from the pre-login session probe) |
| HTTP check at 21:04 IST (real clock) | enquiries queued for the next window, no-consent saved but not called, duplicate rejected, missing key 401, campaign dispatch refused outside legal hours |

Not built (need decisions or partners):
- prepaid credit wallet (OUT-12);
- number KYC/DLT provisioning (OUT-13);
- direct WhatsApp/Google Sheets connectors (use the signed webhooks with n8n/Pabbly).

Live calls still need Retell credentials and approved caller IDs.


Last updated: 27 Nov 2026 · branch `feature/unified-platform` **pushed to GitHub** (`Manima-group/Kokila-Ai-Voice-AGent`). Only executed results are recorded.

## Verification evidence (this checkpoint)
| Check | Command | Result |
|---|---|---|
| Backend tests | `cd backend && pytest -q` (PostgreSQL 16, Redis 7) | **52 passed, 0 failed** (43 existing + 9 new) |
| Migrations | upgrade → downgrade → upgrade per test run; `alembic check` | pass; no drift |
| Existing data | dev DB upgraded from 17 Nov state | existing tenant kept Calling Agent access (9 capabilities) |
| Lint / format / types | `ruff check`, `ruff format --check`, `mypy app` | pass (93 files) |
| Frontend | `npm run lint` / `tsc --noEmit` / `next build` | 0 errors (1 known react-hook-form warning) / pass / pass (33 routes) |
| Browser E2E (Playwright, manual) | signup → /overview; product cards; Calling Agent; Business Assistant; old URL redirect; Super Admin locks Calling Agent → locked card + locked direct URL; ERPNext connect via UI against local test double → Sales quick report; mobile | pass, no page errors |
| GitHub Actions CI | run 45969809558 on `feature/unified-platform` | **all green**: backend (ruff, mypy, 52 tests, pip-audit), frontend (lint, typecheck, build, npm audit), docker (both images built; `docker compose up` started postgres, redis, migrate, api, worker, beat, web; `/ready` = ok; web 200), gitleaks |

Bugs found and fixed during verification: reports' "this month" started a day early (browser UTC conversion) and the same pattern in appointments; Super Admin CLI accepted `.local` emails that login rejected.

## Delivered in the unified-platform milestone
- **Licensing:** capability registry (products + KOK-01…20 + personal mode), plan packages, tenant overrides, platform kill switches, dependency validation with cascade, revision checks, audit; enforced on every API surface; `/me/capabilities`.
- **Overview** product chooser (reference design), platform/contextual navigation, product switcher, notifications, profile; locked states; route redirects.
- **Calling Agent** workspace (all previous features preserved under `/calling-agent`).
- **Business Assistant:** business + personal modes, LLM adapters (OpenAI/Anthropic, explicit model), tool loop, approvals bound to argument hash, user-approved memory, reminders → notifications, preferences (name/language/wake phrase gated by `assistant.identity`), browser voice with mic/speaker mute and barge-in, quick reports without LLM.
- **Kokila Connect:** 14-connector catalog, encrypted verified connections, ERPNext and Manima Hub adapters, governed metrics with provenance, SSRF guard, integrations UI.
- **Super Admin:** per-tenant Products & features matrix.
- **Docs:** ARCHITECTURE, MASTER_SPECIFICATION, DATABASE_MIGRATION_GUIDE, INTEGRATION_GUIDE, USER_GUIDE, SUPER_ADMIN_GUIDE, API (144 operations), SECURITY_GUIDE, TEST_PLAN, traceability CSV.

## Traceability summary (`REQUIREMENTS_TRACEABILITY.csv`, 50 rows)
implemented_tested 15 · implemented 2 · mock_verified 9 · partial 7 · blocked 5 · not_started 12.

## Blockers (external)
1. **Two codebases on GitHub** — `main` holds a separate V5 foundation (PR #1, `apps/` + `services/` layout, unrelated history); this work is on `feature/unified-platform`. GitHub cannot open a PR between unrelated histories; the owner must choose which line continues (or ask for a port of features into the other).
2. **LLM** — no OpenAI/Anthropic key or chosen model; Business Assistant chat returns "not configured" (quick reports work).
3. **Realtime voice** — LiveKit / OpenAI Realtime / Deepgram / ElevenLabs not evaluated (no accounts); no Telugu/Hindi/English audio benchmarks; Retell lacks Telugu.
4. **Connectors** — live ERPNext instance; Manima Hub must implement `/kokila/v1` endpoints; Zoho, Tally, Salesforce, SAP, Dynamics, Gmail, Outlook, WhatsApp, Teams, Slack need vendor sandboxes/OAuth apps.
5. **Retell, Razorpay, Google** live verification; Brave key for research.
7. Legal review (TRAI/DLT/DPDP) and independent penetration test.

## Not started (independent work remaining)
PostgreSQL RLS · MFA + password reset · pgvector RAG and feedback review · vision/documents · meetings · proactive alerts · visual workflow builder · embeddable SDK/widget · private deployment · marketplace · Terraform · XLSX/PDF exports · Playwright E2E in CI · OpenTelemetry.

## Next actions
1. Decide between `main` (V5 foundation) and `feature/unified-platform`, or merge features across.
2. Provide LLM provider + model + key and an ERPNext test site → run live verification and record here.
3. Implement RLS, MFA/password reset, pgvector knowledge retrieval, then the remaining v5.0 modules in traceability order.

## 2026-12-03 — Phase: Kokila Voice (India engine), branch `feature/india-voice-engine`
- New provider `kokila`: Plivo (India region) + `voice` service (Pipecat 1.17, Sarvam Saaras v4 / Bulbul v3, Sarvam or OpenAI LLM).
- API: `/api/v1/voice-engine/plivo/{answer,hangup,transfer}` with Signature V3; engine events signed into `/webhooks/kokila` pipeline.
- Verified: 15 engine tests + 4 runtime tests (pipeline construction for all 7 languages), full backend suite, ruff, mypy, pip-audit, compose config (dev + prod).
- Not verified: a live phone call (needs Plivo India account with KYC and a Sarvam key). The `voice` image is built, started and health-checked in CI. Merged as PR #6.
- Next: live call test with Manima's accounts; then phase 2 (WhatsApp during/after calls), phase 3 (Google Sheets lead source, HubSpot/Zoho).

## 2026-12-03 — Retell error detail
- Provider sync errors now include Retell's own reason (HTML stripped, any `key_…` masked, 200 chars max) plus a plain hint for 401/402/403/422, so "Retell API error 403" on the agent page says why.
- Tests: `tests/test_retell_errors.py` (5). Full suite passes locally.

## 2026-12-04 — Razorpay checkout gaps (branch `fix/razorpay-checkout-gaps`)
- Existing integration audited against Razorpay Standard Checkout: order, modal, signature verify and webhook were present. Fixed: modal dismiss / payment.failed / post-payment errors in the UI; checkout no longer requires the webhook secret; verify confirms capture with Razorpay (amount, order, status) under a row lock; clear error for rejected keys; ₹1 minimum.
- Tests: 5 new billing tests (fail before, pass after); full suite 130 passed. Live test-mode payment not run here (Razorpay API unreachable from the build sandbox).

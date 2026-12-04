# Integration Guide (Kokila Connect)

Connections are **read-only by default**, stored encrypted, and marked **Connected** only after a live verification succeeds. Planned connectors show "Coming soon" and cannot be connected or faked.

| Connector | Status | Auth | What Kokila reads/does |
|---|---|---|---|
| Manima Hub | Adapter implemented; **Hub-side endpoints pending** | Bearer token | Metrics via the Kokila Connect host protocol |
| ERPNext | Implemented; verified against a local test double only | API key + secret | Sales invoices, receivables, stock (Bin) |
| Google Calendar | Implemented (OAuth) | OAuth 2.0 | Availability and bookings (Calling Agent) |
| n8n | Implemented (signed webhooks) | HMAC secret | Receives Kokila events |
| Zoho CRM, Tally, Salesforce, SAP, Dynamics, Gmail, Outlook, WhatsApp, Teams, Slack | **Planned** | — | Not yet implemented; need vendor sandbox accounts |

## Razorpay (payments)
- `.env`: `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET` (test keys start with `rzp_test_`) enable checkout. `RAZORPAY_WEBHOOK_SECRET` enables the webhook. The secret key never reaches the browser: the API returns only the key id with each order.
- Flow: **Credits & billing** → `POST /billing/credits/topup` or `/billing/checkout` creates the order (minimum ₹1) → Razorpay Standard Checkout → `POST /billing/verify` checks the signature (HMAC-SHA256 of `order_id|payment_id`, 400 on mismatch) and confirms capture with Razorpay → credits or plan plus GST invoice.
- Webhook (recommended, backup for closed browsers): Razorpay → Settings → Webhooks → URL `https://<api host>/api/v1/webhooks/razorpay`, events `payment.captured`, `payment.failed`, `order.paid`, secret = `RAZORPAY_WEBHOOK_SECRET`.
- Bad keys show "Razorpay rejected the API keys" (`payment_provider_auth`, 502).
- Test in Test Mode with UPI `success@razorpay` or Razorpay's test cards.

## Voice providers
- **Retell:** `VOICE_PROVIDER=retell`, `RETELL_API_KEY`. Agents sync to Retell; numbers are Retell numbers or imported SIP numbers.
- **Kokila Voice (India):** `VOICE_PROVIDER=kokila` with Plivo India and Sarvam. Setup, call flow and security: [KOKILA_VOICE_INDIA.md](KOKILA_VOICE_INDIA.md).

## ERPNext
1. In ERPNext create a user with read access to Sales Invoice, Company and Bin (a reporting role). Open the user → **API Access → Generate Keys**.
2. Kokila → **Integrations → ERPNext → Connect**: site URL (`https://erp.example.com`), API key, API secret → **Save and test**.
3. Kokila calls `GET /api/method/frappe.auth.get_logged_user` with `Authorization: token <key>:<secret>`. Success → Connected (shows the ERPNext user). Failure → Needs attention with the reason; the connection is never used.
4. Metrics (Business Assistant quick reports and the `run_metric` tool):
   - `erpnext.sales_total` — net sales = Σ `base_net_total` of submitted Sales Invoices by `posting_date` (returns negative); also gross incl. tax, invoice and return counts, daily chart.
   - `erpnext.sales_compare` — same, vs. the previous period of equal length.
   - `erpnext.overdue_invoices` — submitted, `outstanding_amount > 0`, `due_date < today`.
   - `erpnext.customer_outstanding` — outstanding grouped by customer.
   - `erpnext.low_stock` — Bin rows with `actual_qty <= threshold` (default 10).
   Results larger than 20 000 rows are refused (narrow the period) rather than truncated silently.

## Manima Hub — Kokila Connect host protocol
Manima Hub (or any Manima app) implements two endpoints; Kokila does the rest.
```
GET  {base}/kokila/v1/manifest          → {"host": "manima-hub", "metrics": [{"key": "sales_total", "title": "Sales"}]}
POST {base}/kokila/v1/metrics/{key}     body {"date_from","date_to",...} → MetricResult JSON
Authorization: Bearer <scoped read-only token>
```
MetricResult: `{metric, title, definition, period:{from,to}, kpis:[{label,value,unit}], table:{columns,rows}|null, chart:{type,x,series:[{name,values}]}|null, warnings:[], source:{...}}`.
**Blocker:** these endpoints do not exist in Manima Hub yet; until they do, verification returns "does not expose the Kokila Connect endpoint".

## Instant leads (speed-to-lead)
Calling Agent → **Instant leads → New lead source**. Each source has its own intake key (shown once; only a SHA-256 is stored) and, when instant calling is on, its own always-on call queue (a campaign of kind `instant`).

```bash
curl -X POST $API/api/v1/intake/leads \
  -H "X-Kokila-Key: kkl_…" -H "Content-Type: application/json" -H "Idempotency-Key: enquiry-123" \
  -d '{"phone":"+919876543210","name":"Priya","consent":true,"external_id":"enquiry-123","fields":{"budget":"80L"}}'
# 202 {"intake_id":"…","status":"queued","call":"queued_now","reason":null}
```

* `Authorization: Bearer kkl_…` is accepted instead of `X-Kokila-Key`. Keep the key on your server; never put it in browser code.
* `consent: true` records a voice consent for the source's purpose with your consent wording, time, IP and external id as evidence. Without it the enquiry becomes a lead but is **never called**.
* Idempotent on `external_id`, else `Idempotency-Key`, else phone + date. The same number is never queued twice from one source.
* `call` is `queued_now` (dialled by a worker within seconds; the 15-second scheduler is the fallback), `scheduled_next_window` (outside 09:00–21:00 IST or the source's hours), `waiting_campaign_paused` or `not_called`. `status` is one of `queued`, `no_consent`, `suppressed`, `called_recently`, `duplicate`, `invalid`.
* Rate limits: `RATE_LIMIT_INTAKE_PER_MINUTE` (default 120) per source and per IP.
* **Google Sheets / website forms / Pabbly / n8n:** the Instant leads page shows ready-to-paste cURL, server-side form and Apps Script examples.

### Meta (Facebook / Instagram) Lead Ads
1. Create a lead source of kind **Meta Lead Ads** with your Page ID and Meta app secret.
2. In the Meta app → Webhooks → Page, subscribe to `leadgen` with the callback URL `…/api/v1/webhooks/meta/{source_id}` and the verify token shown on the page.
3. Add a Page access token with `leads_retrieval`. Until then, leads are stored as `pending_fetch` and not called.

Every POST is verified with `X-Hub-Signature-256` (HMAC-SHA256 with the app secret). Entries for other pages, and for forms outside the optional form allow-list, are ignored. Lead details are fetched from the Graph API (`META_GRAPH_VERSION`, default `v23.0`). Secrets are stored Fernet-encrypted. The consent wording you record must match the disclaimer on your Meta form.

## Public API (server-to-server)
Calling Agent → Developers → **Create key**. Base URL: `{PUBLIC_BASE_URL}/api/v1/public`, with `Authorization: Bearer kk_live_…`.

| Method | Path | Scope | Notes |
|---|---|---|---|
| GET | `/me` | any | Organisation, key, billing mode and balance |
| GET | `/agents` | `calls:read` | Published agents with channel and voice tier |
| POST | `/calls` | `calls:write` | `{agent_id, phone, name?, from_phone_number_id?, purpose="sales", consent?: {source, evidence}, variables?, dry_run?}` |
| GET | `/calls/{request_id}` | `calls:read` | Queue status, attempts, last outcome, call summary and extracted fields |

How `POST /calls` behaves:
* It uses an always-on API queue per (agent, number, purpose): one attempt, the caller decides about retries.
* Without consent on file or in the request, it returns `409 call_not_allowed`.
* `dry_run: true` returns every check (`outbound_enabled_for_plan`, `plan_or_credits`, `agent_and_number_ready`, `consent_and_do_not_call`, `calling_hours`) and dials nobody.
* Repeating the same `Idempotency-Key` with the same key returns the original request (`"replayed": true`).
* `variables` are passed to the agent as dynamic variables.

Results arrive through the signed outbound webhooks below (`call.analyzed`).

## Outbound webhooks / n8n
Calling Agent → Automations: add an HTTPS endpoint and copy the one-time signing secret. Verify `X-Kokila-Signature = sha256=HMAC_SHA256(secret, "{X-Kokila-Timestamp}." + body)`. Events: `call.*`, `call.handoff_requested`, `appointment.*`, `contact.opted_out`, `lead.received`. Failed deliveries retry with backoff (max 8) then dead-letter.

`call.ended` and `call.analyzed` carry `contact` (id, phone, name), `campaign_id`, `summary`, `sentiment` and `extracted` (the agent's post-call fields: outcome, budget, requirement, `callback_at`, …). Use them to update a CRM or Google Sheet, or to send a WhatsApp message through n8n or Pabbly.

## Adding a connector
1. Add a `ConnectorSpec` in `app/connect/registry.py` (adapter `planned` until real).
2. Implement an adapter with `verify()` and read methods (timeouts, 401/403 → `connector_unauthorized`, no secrets in errors).
3. Add governed metrics with documented formulas in `app/connect/metrics.py`.
4. Add contract tests with `httpx.MockTransport`, then verify against the vendor's sandbox before marking it implemented.

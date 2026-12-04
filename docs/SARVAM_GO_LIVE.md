# Going live with Sarvam: Kokila in front, Sarvam carries the calls

Your customers only ever use **Kokila**. Sarvam's hosted voice agents do the talking underneath. Every call,
transcript, recording, lead, outcome and credit shows up in Kokila.

```
                 ┌──────────────────────────── Kokila (your product) ────────────────────────────┐
 Business user → │ Agents · Campaigns · Instant leads · Incoming calls · Leads · Credits/Razorpay │
                 └───────┬───────────────────────────────▲──────────────────────────▲────────────┘
     1. Kokila checks consent, DNC,          3. Sarvam POSTs the result      4. Agent tools save leads,
        credits, then asks Sarvam to dial       after every call (webhook)      book appointments mid-call
                 ▼                               │                              │
          Sarvam Voice Agents (STT · LLM · TTS · 11 Indian languages)  ────────┘
                 │ 2. Sarvam talks to the caller over your telephony number
                 ▼
          Exotel (or Twilio / Plivo / Vobiz…) → the customer's phone
```

| What | Who owns it |
|---|---|
| Who gets called, when, consent, DNC, retries, pacing | Kokila |
| The voice conversation (prompt, voice, language) | Sarvam agent, linked from Kokila |
| Call history, transcripts, outcomes, leads, analytics | Kokila (from Sarvam's webhook) |
| Recordings | Stored in Sarvam, played/downloaded through Kokila |
| Credits, top-ups, GST invoices | Kokila (Razorpay) |

Select it with `VOICE_PROVIDER=sarvam`. The other providers (`retell`, `kokila`, `mock`) still work.

---

## Step 1 — Sarvam account and keys

1. Sign up at [dashboard.sarvam.ai](https://dashboard.sarvam.ai) and open **Voice Agents**.
2. Create an API key for the workspace and copy it → `SARVAM_API_KEY`.
3. Note your **org ID** and **workspace ID** → `SARVAM_ORG_ID`, `SARVAM_WORKSPACE_ID`. They are part of every
   Sarvam API path (`/orgs/{org_id}/workspaces/{workspace_id}/…`); you can see them in the dashboard and the API
   reference "try it" panel.
4. Add credit to Sarvam. Pay-as-you-go is ₹3.50 per connected minute (60-second pulses, GST extra), up to
   4 calls at once and 20 calls per minute. Higher plans raise both limits (Pro: 10 at once, 50/min).
   Unanswered, busy and failed calls are free. Check [Sarvam pricing](https://docs.sarvam.ai/voice-agents/pricing) for current rates.

## Step 2 — A phone number (Exotel shown; others work the same way)

Sarvam supports Exotel, Twilio, Plivo, Vobiz, Smartflo, Pulse, Intalk and any SIP trunk, or you can **rent a
number from Sarvam** (₹59 per 30 days + ₹0.20 per 30-second pulse) and skip this step's Exotel part.

**In Exotel** (KYC done, an Exophone bought):
1. Settings → API Settings: copy **Account SID**, **API Key**, **API Token** (the token is shown once).
2. App Bazaar → create an app → add the **Voicebot** applet in the call-start flow:
   * URL: `https://apps.sarvam.ai/api/app-runtime/channels/exotel`
   * Record this? **on**, channels **single**, format **MP3**, Encrypt DTMF **off**.
3. My Numbers → assign this app to the Exophone.

**In Sarvam** → Deploy → Phone Numbers → Add connection → Exotel:
* Account SID, API Key, API Token, Base URL `api.in.exotel.com` (India).
* Add the Exophone to the connection.
* Copy the **connection ID** → `SARVAM_CONNECTION_ID`.

## Step 3 — Build the voice agent in Sarvam

Build it in the dashboard, or let Claude do it through **Sarvam's MCP server**:

```bash
claude mcp add --transport http sarvam-voice-agents https://mcp.sarvam.ai/voice-agents
```

(Sign in with your Sarvam account; the token lasts 24 hours.) Then ask Claude to "create an agent for Acme Realty
that qualifies 2BHK buyers in Hindi and Telugu" and to configure its tools as below.

So that Kokila understands the call, have the agent set these **agent variables** before it ends:

| Variable | Value | Kokila uses it for |
|---|---|---|
| `call_outcome` | one of `interested`, `qualified`, `not_interested`, `callback_requested`, `appointment_requested`, `appointment_confirmed`, `do_not_call`, `voicemail`, `human_transfer` | Call outcome, lead status and score, DNC on `do_not_call`, campaign retries |
| `call_summary` | one or two sentences | Call summary, CRM webhooks |
| `sentiment` | `positive` / `neutral` / `negative` | Analytics |
| anything else (`budget`, `customer_name`, `callback_at`…) | free text | Shown as extracted data on the call and sent in `call.analyzed` webhooks |

Kokila passes these variables **into** every outbound call, so the agent can greet people by name:
`customer_name`, `previous_call_summary`, `previous_call_outcome`, plus any columns from your campaign list.

**Live tools** (optional, mid-call): add Sarvam API tools that call Kokila's public tool endpoints with a Kokila API
key (`capture_lead`, `book_appointment`, `check_availability`, `record_opt_out`, `request_human`). Exact settings:
[INTEGRATION_GUIDE.md → Sarvam agent tools](INTEGRATION_GUIDE.md).

Publish the agent and note its **agent ID** (`app_id`) and **version number**.

## Step 4 — Connect Sarvam's webhook to Kokila

1. Sarvam → Settings → Webhooks → **Add webhook**:
   * Name: `kokila`
   * Callback URL: `https://<your Kokila API host>/api/v1/webhooks/sarvam`
2. Copy the **signing secret** shown once (starts with `whsec_`) → `SARVAM_WEBHOOK_SECRET`.

Saved webhooks are signed (`Sarvam-Signature`, HMAC-SHA256, checked within 5 minutes). Outbound calls placed by
Kokila carry their own webhook URL with a token derived from the same secret, so you configure nothing more for them.
If you ever must type a one-off webhook URL into Sarvam instead of choosing the saved one, use the tokened URL:
`docker compose exec api python -m app.cli sarvam-webhook-url`.

## Step 5 — Configure and restart Kokila

In `.env` on the server:

```dotenv
PUBLIC_BASE_URL=https://api.your-domain.in     # must be public HTTPS: Sarvam calls it
VOICE_PROVIDER=sarvam
SARVAM_API_KEY=...
SARVAM_ORG_ID=...
SARVAM_WORKSPACE_ID=...
SARVAM_CONNECTION_ID=...
SARVAM_WEBHOOK_SECRET=whsec_...
```

```bash
docker compose up -d api worker beat
curl -fsS https://api.your-domain.in/ready     # "voice_provider": "sarvam", "sarvam_missing": []
```

`ENVIRONMENT=production` refuses to start while any of these is missing.

## Step 6 — Link the agent and the number in Kokila

1. Calling Agent → **AI Agent Builder → New agent**. The agent shows a **Sarvam** box: enter the Sarvam agent ID and
   version from Step 3, save, **Publish**. (Publishing without the link is refused with a clear message. When you
   publish a new version in Sarvam, update the version here and publish again.)
2. Calling Agent → **Phone numbers → Add**: the same Exophone (`+91…`), outbound enabled, and pick the agent for
   incoming calls.
3. Sarvam → Deploy → **Inbound** → create a deployment: the same agent and version, the Exotel connection and
   number, and choose the saved **kokila** webhook.

## Step 7 — Test

1. Kokila → **Voice testing → Test call** to your own mobile. Sarvam rings you from the Exophone.
2. Hang up. Within a few seconds **Call History** shows the call with duration, transcript (in the spoken language,
   with English alongside), summary, outcome and a **Download recording** button. If the outcome is positive, the
   caller is in **Leads**.
3. Call the Exophone from another phone: the inbound call appears the same way, as an incoming call.
4. Prepaid workspaces: **Credits & billing → Statement** shows the call debit (30-second blocks at your rate).

## Step 8 — Payments (Razorpay) and pricing

1. Razorpay dashboard → API Keys → `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` (start with `rzp_test_…`).
2. Razorpay → Settings → Webhooks → URL `https://<api host>/api/v1/webhooks/razorpay`, events `payment.captured`,
   `payment.failed`, `order.paid`; secret → `RAZORPAY_WEBHOOK_SECRET`.
3. Test a top-up in Test Mode with UPI `success@razorpay`, then switch to live keys after Razorpay's KYC.
4. Set your selling price as Super Admin (**Credit rates**). Defaults are ₹5.00/min standard and ₹6.80/min premium,
   billed in 30-second blocks. Your cost is roughly Sarvam ₹3.50/min plus Exotel's per-minute charge plus GST, so
   check the margin for your Exotel plan.
5. Keep the Sarvam account topped up: Sarvam bills you, Kokila bills your customers.

## Step 9 — Compliance (India)

* Outbound: Kokila only dials people with recorded consent for the campaign purpose and skips your DNC list.
  Exotel also refuses NDNC-registered numbers; Kokila shows Sarvam's reason (for example
  "Phone number is registered under TRAI NDNC") on the failed call.
* Use a 1600-series number for service/transactional calls and register DLT where required.
  See [TELECOM_COMPLIANCE_CHECKLIST.md](TELECOM_COMPLIANCE_CHECKLIST.md).

## How it works (for developers)

* Provider: `backend/app/voice/providers/sarvam.py`.
* Outbound: `POST https://apps.sarvam.ai/api/outbounds/v1/orgs/{org}/workspaces/{ws}/outbounds` with
  `app_config` (agent, version, connection, `agent_variables`), `user_config` and `webhook_config` (tokened URL +
  Kokila metadata). Sarvam's `attempt_id` is the Kokila `provider_call_id`. The idempotency key is reserved in Redis
  (`sv:idem:*`) before dialling, so a retry never rings someone twice.
* Webhooks: `POST /api/v1/webhooks/sarvam`. Accepts a valid `Sarvam-Signature`/`Sarvam-Timestamp` pair (saved
  webhooks) or the `?token=` from Kokila's own outbound URL. Both the instant-outbound payload (`attempt_id`,
  `status`) and the inbound-deployment payload (`deployment_id`, `user_phone_number`, `agent_phone_number`) are
  handled. One final event per call (`call_analyzed` when connected, `call_ended` otherwise) goes through the durable
  webhook store, dedupe, the call state machine, lead rules, credits and outgoing `call.*` webhooks.
* Inbound calls resolve to a workspace by the number Sarvam reports (`agent_phone_number`) — the number must be
  added in Kokila.
* Recordings: `GET /api/v1/calls/{id}/recording` (needs `calls:transcript`) streams the WAV from Sarvam's analytics
  API with the server's key, and is audited.

## Limits to know

* **Inbound calls are answered by Sarvam before Kokila hears about them**, so Kokila cannot refuse an incoming call
  when a prepaid workspace is out of credits or the number's rental is overdue; the call is still recorded and
  charged afterwards. Pause the Sarvam inbound deployment for workspaces that should stop answering.
* Ending a live call from Kokila is not available (Sarvam has no API for it).
* Campaigns created inside Sarvam are not imported. Run campaigns from Kokila, which dials through Sarvam.
* Not yet tested against a live Sarvam account. Payloads follow Sarvam's published docs (December 2026); run Step 7
  before going live and keep an eye on **Developers → API activity** and the API logs for `invalid_signature`.

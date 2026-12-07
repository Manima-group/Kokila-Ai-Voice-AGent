# Going live with Sarvam behind Kokila

**Kokila is the only product your customers see.** They sign up in Kokila, buy credits in Kokila, rent numbers in
Kokila, build agents in Kokila, call and get called through Kokila, and see every call, transcript, recording and lead
in Kokila. Sarvam's voice agents do the talking underneath, on one Sarvam account that only Manima (you) owns.
Customers never get a Sarvam login, key or ID.

```
 Customers ──► Kokila (sign up · credits/Razorpay · agents · "Get a number" · campaigns · calls · leads · dashboards)
                 │  dials through ▲ every result comes back        ▲ prompt at call start   ▲ live tools
                 ▼                │ (webhook)                       │ (on_start tool)        │ (save lead, book…)
               Manima's Sarvam workspace: "kokila-runtime" agent + one "line" agent per number
                 │
               Exotel / Sarvam numbers ──► the caller's phone
```

| Who | Does what | Where |
|---|---|---|
| **Customer** | Everything: agents, numbers, credits, calls, results | Kokila only |
| **Manima (Super Admin)** | One-time Sarvam setup, stocking numbers, prices | Sarvam dashboard (or Claude + Sarvam MCP) and Kokila → Super Admin → Voice platform |
| **Kokila (automatic)** | Builds each call's prompt, dials, creates/pauses/releases Sarvam inbound lines, records results, charges credits | — |

Why Manima still touches Sarvam: Sarvam's public API can place calls, run inbound lines and send webhooks, but it
**cannot create agents or buy numbers** (those are dashboard or MCP only, as of December 2026). So Manima builds one
shared agent once, and adds each number to Kokila's store when buying it. Customers never notice.

---

## Part A — Manima's one-time setup

### A1. Sarvam account and keys
1. Sign up at [dashboard.sarvam.ai](https://dashboard.sarvam.ai) with Manima's account and open **Voice Agents**.
2. Create an API key → `SARVAM_API_KEY`. Note the **org ID** and **workspace ID** → `SARVAM_ORG_ID`,
   `SARVAM_WORKSPACE_ID` (they appear in every Sarvam API path and in the API reference "try it" panel).
3. Choose a plan and add credit. Pay-as-you-go is ₹3.50 per connected minute (GST extra) with **4 calls at once and
   20 per minute for all your customers together**; Pro (₹9,999 minimum) gives 10 at once, Growth 30. Unanswered
   calls are free. See [Sarvam pricing](https://docs.sarvam.ai/voice-agents/pricing).

### A2. Telephony
Pick one:
* **Rent numbers from Sarvam** (simplest): Deploy → Phone Numbers → Add connection → Rent from Sarvam, finish KYC.
  ₹59 per number per 30 days plus ₹0.20 per 30-second pulse.
* **Exotel**: in Exotel copy Account SID, API Key, API Token; App Bazaar → new app with the **Voicebot** applet,
  URL `https://apps.sarvam.ai/api/app-runtime/channels/exotel`, recording on (single channel, MP3). In Sarvam:
  Deploy → Phone Numbers → Add connection → Exotel (Base URL `api.in.exotel.com`).

Copy the connection ID → `SARVAM_CONNECTION_ID`.

### A3. Webhook
Sarvam → Settings → Webhooks → Add webhook: name `kokila`, URL `https://<your Kokila API host>/api/v1/webhooks/sarvam`.
Copy the signing secret (shown once, starts `whsec_`) → `SARVAM_WEBHOOK_SECRET`. Kokila signs the webhook URL it gives
Sarvam with a token derived from this secret, and checks `Sarvam-Signature` on signed deliveries.
`SARVAM_WEBHOOK_ID` is optional and not used for calls: Sarvam's instant-outbound API needs an inline webhook URL, so
Kokila always sends `{PUBLIC_BASE_URL}/api/v1/webhooks/sarvam?token=…`. `PUBLIC_BASE_URL` must therefore be the live
public URL of the API (not a placeholder), and it must be updated if a quick tunnel restarts.

### A3b. Post-call fields on the runtime agent (lead stage and requirement)
Kokila sorts each lead from what Sarvam extracts after the call. On `kokila-runtime`, add these agent variables with
**Update after interaction** on (Super Admin → Voice platform shows the same list):

| Variable | Type | Used for |
|---|---|---|
| `outcome` | enum: interested, qualified, not_interested, callback_requested, appointment_requested, appointment_confirmed, voicemail, human_transfer, do_not_call | Call outcome and the lead's stage and score |
| `customer_name` | string | Contact name (if empty) |
| `interest`, `budget`, `timeline` | string | Lead details |
| `callback_at` | string, ISO 8601 India time | Lead's next follow-up (and campaign retry time) |
| `sentiment` | enum: positive, neutral, negative | Call sentiment |
| `call_summary` | string | Call summary and the lead timeline |

Commit the agent and set `SARVAM_RUNTIME_APP_VERSION` to the new version. Kokila ignores the variables it sends in
(`kokila_*`, `company_name`, `user_name`), so the prompt and tool token never reach a lead.

### A4. Configure Kokila (first pass)
```dotenv
PUBLIC_BASE_URL=https://api.your-domain.in      # public HTTPS, Sarvam calls it
VOICE_PROVIDER=sarvam
SARVAM_API_KEY=...
SARVAM_ORG_ID=...
SARVAM_WORKSPACE_ID=...
SARVAM_CONNECTION_ID=...
SARVAM_WEBHOOK_SECRET=whsec_...
SARVAM_WEBHOOK_ID=...
```
Restart (`docker compose up -d api worker beat`) and open **Super Admin → Voice platform & numbers**. It shows the
values for the next step: the `KOKILA_TOOL_KEY` secret and the exact runtime agent to build.

### A5. Build the "kokila-runtime" agent in Sarvam (once)
Easiest: let Claude do it through Sarvam's MCP server, pasting the JSON from the Voice platform page:
```bash
claude mcp add --transport http sarvam-voice-agents https://mcp.sarvam.ai/voice-agents
```
What the agent needs (all shown on the Voice platform page):
* **Instructions**: the template shown (it is just `{{kokila_instructions}}` plus outcome rules). Each call fills
  it with the customer's own Kokila agent prompt, knowledge and business rules.
* **Agent variables**: `kokila_instructions`, `kokila_greeting`, `kokila_company`, `kokila_language`,
  `kokila_tools`, `kokila_transfer_number`, `kokila_tool_token`.
* **Workspace secret** `KOKILA_TOOL_KEY` = the value shown.
* **API tools** `capture_lead`, `check_availability`, `book_appointment`, `record_opt_out`,
  `request_human_transfer`: `POST https://<api host>/api/v1/webhooks/sarvam/tools/<name>`, header
  `X-Kokila-Tool-Key` from the secret, body `{"token": "{{kokila_tool_token}}", "phone": "@User Identifier",
  "interaction_id": "@Interaction ID", …}`.
* At the end of the call it sets `call_outcome`, `call_summary` and `sentiment`.

Publish it, then add to `.env` and restart:
```dotenv
SARVAM_RUNTIME_APP_ID=<the agent's ID>
SARVAM_RUNTIME_APP_VERSION=<its version>
```
`/ready` must now show `"sarvam_missing": []`. When you improve the runtime agent later, publish a new version in
Sarvam (**Commit**), set `SARVAM_RUNTIME_APP_VERSION` to the new number and recreate api/worker/beat; every call uses it
from then on (no need to republish Kokila agents). Sarvam rejects a call that sends a variable the version lacks, so add
variables before committing.

### A6. Stock numbers (each time you buy one)
1. Buy or import the number in Sarvam (A2).
2. In Kokila → Super Admin → Voice platform → **Add number**: the number, type, region and (optional) monthly rent.
3. Click **Line setup**. Clone `kokila-runtime` in Sarvam as the agent named there and add the `kokila_context`
   on-start tool shown (it carries this number's private line token). Publish it and enter its ID and version on
   the number (**Edit**). The store shows "not set up" until you do.

That is all. Customers can now rent the number from **Phone numbers → Get a number**; Kokila creates the Sarvam
inbound line itself.

### A7. Payments and prices
1. Razorpay → API keys → `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`. Webhook `https://<api host>/api/v1/webhooks/razorpay`
   (events `payment.captured`, `payment.failed`, `order.paid`) → `RAZORPAY_WEBHOOK_SECRET`. Test with UPI
   `success@razorpay`, then switch to live keys after Razorpay KYC.
2. Super Admin → **Credit rates**: what customers pay per minute (default ₹5.00 standard / ₹6.80 premium, 30-second
   blocks) and per number per 30 days (default ₹649). Your cost is about ₹3.50/min to Sarvam plus telephony and GST.
3. Keep Manima's Sarvam wallet topped up. Sarvam bills Manima; Kokila bills customers.

---

## Part B — What a customer does (all in Kokila)

1. **Sign up** and buy credits (**Credits & billing → Add credits**, Razorpay).
2. **AI Agent Builder → New agent**: pick a template, write the greeting and instructions, choose languages and
   tools, **Publish**.
3. **Phone numbers → Get a number**: choose a number, pick the agent that answers it, **Rent**. The first 30 days are
   charged from credits; the line answers within seconds. **Release** gives it back.
4. **Voice testing → Test call** to their own phone, then **Instant leads**, **Campaigns** or the public API for
   real calling.
5. **Call History**, **Leads**, **Performance**: every call with transcript (spoken language + English), summary,
   outcome, recording download, leads created and credits used.

Kokila keeps enforcing consent, the DNC list, calling hours, pacing and credits before any call is placed. Incoming
calls when the workspace is out of credits, has no agent on the number or its rent is overdue get a short "this
number cannot take calls right now" message; an overdue number's line is paused automatically.

## Part C — Test before go-live
1. As a test customer: publish an agent, rent a number, place a test call. The call should appear in Call History
   with transcript, outcome and recording; an "interested" caller appears in Leads; prepaid credits go down.
2. Call the rented number from another phone: the agent greets with the customer's greeting and knows their business.
3. During a call, say your name and requirement: a lead appears (live tool).
4. Run a credits-empty test: the line plays the closed message.

## How it works (developers)
* Provider `backend/app/voice/providers/sarvam.py`; number store `backend/app/telephony/store.py`.
* Every Kokila agent maps to `"<runtime app>@<version>#<suffix>"`. Outbound calls send the agent's published prompt,
  greeting, language, tools and a signed 24-hour `kokila_tool_token` as `agent_variables` (+ `app_overrides` for the
  first message and language). Dial idempotency is reserved in Redis.
* Inbound: renting creates a Sarvam deployment (`POST …/app-authoring/v1/…/deployments`) on the number's line agent
  with Kokila's webhook; no agent / overdue → `PUT …/status {"action":"pause"}`; release → `DELETE`. The line agent's
  on-start tool calls `POST /api/v1/webhooks/sarvam/context` (tool key + per-line HMAC token) and gets the renting
  workspace's agent, or the closed-line message.
* Tools: `POST /api/v1/webhooks/sarvam/tools/{tool}` (tool key + call token) runs Kokila's shared tool code for the
  token's workspace; only tools the agent allows (opt-out always).
* Results: `POST /api/v1/webhooks/sarvam` (Sarvam signature or Kokila's URL token) → durable store → call state,
  transcript, outcome, leads, DNC, campaign retries, credits, `call.*` webhooks. Recordings: `GET /calls/{id}/recording`.

## Limits and things to verify live
* Not yet tested against a live Sarvam account. Verify in Part C especially that Sarvam fills `{{kokila_instructions}}`
  inside the instructions and that the on-start tool's reply is saved into variables before the greeting.
* Sarvam's concurrency limit is shared by all customers; raise the Sarvam plan as usage grows.
* Kokila cannot hang up a live call (no Sarvam API for it).
* Stocking a number needs the Sarvam dashboard or MCP (no API to buy numbers or clone agents).

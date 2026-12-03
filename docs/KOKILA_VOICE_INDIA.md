# Kokila Voice (India) — setup and operations

Kokila Voice is Kokila's own calling engine for India. It is a second voice provider next to Retell, selected with
`VOICE_PROVIDER=kokila`. Nothing else in the product changes: agents, campaigns, instant leads, inbound, consent,
credits, leads and analytics work the same way.

| Part | Does | Where it runs |
|---|---|---|
| **Plivo** (India data region) | +91 numbers, dials and receives calls, streams call audio | Plivo, Mumbai |
| **`voice` service** (Pipecat) | Runs the conversation for each call | Your server (`docker compose --profile voice`) |
| **Sarvam** | Speech-to-text (Saaras v4), text-to-speech (Bulbul v3) and the default LLM | Sarvam API |
| **Kokila API** | Answers Plivo callbacks, records events, runs agent tools | Your server (`api`) |

Languages: English, Hindi, Telugu, Tamil, Kannada, Malayalam and Marathi. An agent with one language listens in that
language; an agent with several lets speech-to-text detect the language (code-mixed speech is supported).

## How a call flows

```
Outbound: dialler -> KokilaVoiceProvider -> Plivo "Make call" (answer_url ?cid=kv_…)
Inbound:  caller -> Kokila number -> Plivo application "kokila_voice" -> answer_url

Plivo --POST answer_url (Signature V3)--> api /api/v1/voice-engine/plivo/answer
      <-- <Stream bidirectional> wss://VOICE_ENGINE_WS_URL/ws/{call id}?t={signed token, 2 min}
Plivo <==== audio (mu-law 8 kHz) ====> voice /ws/{call id}: Sarvam STT -> LLM (+ agent tools) -> Sarvam TTS
voice --signed events (call_started, call_ended, call_analyzed)--> same pipeline as /webhooks/kokila
Plivo --POST hangup_url--> api (records unanswered / busy / failed calls)
```

- Call state lives in Redis for 6 hours (`kv:call:*`). The agent, prompt, knowledge and tools are read from the
  **published** agent version when each call starts, so publishing takes effect on the next call.
- Outbound dialling is idempotent: the attempt's idempotency key is reserved in Redis before Plivo is asked to dial,
  so a retry never rings the same person twice. A dial that Plivo rejects releases the key.
- Agent tools (capture lead, availability, booking, opt-out) run through the same code as Retell tool webhooks.
  "End call" lets the goodbye finish, then hangs up. "Transfer" moves the caller to the agent's transfer number with
  the Kokila number as caller ID.
- After the call, the LLM writes the summary, sentiment and the agent's post-call fields (outcome, call-back time…).
  Values outside the allowed choices are dropped, never guessed.

## Accounts you need

1. **Plivo, India data region.** The data region is chosen at signup and cannot be changed. Only India-registered
   businesses can rent Indian numbers; KYC needs a business registration certificate (COI or Udyam) and the business
   PAN or GST certificate. Rent numbers in the Plivo console after KYC.
   - Inbound: an ordinary +91 number.
   - Outbound sales/promotional calls: 140-series numbers (registered under TCCCPR).
   - Outbound service/transactional calls: 1600 (BFSI) or 1601 (other sectors).
2. **Sarvam AI** API key (sign-up includes free credits).
3. Optional: **OpenAI** key if you set `VOICE_ENGINE_LLM=openai`.

## Configure

In `.env`:

```dotenv
VOICE_PROVIDER=kokila
PLIVO_AUTH_ID=...
PLIVO_AUTH_TOKEN=...
SARVAM_API_KEY=...
VOICE_ENGINE_SECRET=...            # python -c "import secrets;print(secrets.token_urlsafe(48))"
PUBLIC_BASE_URL=https://api.example.com          # Plivo calls the API here
VOICE_ENGINE_WS_URL=wss://api.example.com        # Plivo streams audio here (/ws/* -> voice service)
VOICE_ENGINE_LLM=sarvam            # or openai
```

Start everything including the voice service:

```bash
docker compose --profile voice up -d --build
curl -s $PUBLIC_BASE_URL/ready      # "voice_provider":"kokila","voice_engine_missing":[]
curl -s http://localhost:8010/health
```

**Production (Caddy):** `infrastructure/docker/Caddyfile` already sends `/ws/*` on `API_DOMAIN` to the voice service,
so `VOICE_ENGINE_WS_URL=wss://$API_DOMAIN`.

**Local testing with tunnels:** run two tunnels, one to the API port and one to `VOICE_PORT` (8010), e.g.
`cloudflared tunnel --url http://localhost:8002` and `cloudflared tunnel --url http://localhost:8010`. Put the first
in `PUBLIC_BASE_URL` (https) and the second in `VOICE_ENGINE_WS_URL` (as `wss://…`). Quick tunnels change address on
restart: update `.env`, recreate the containers, and pick the answering agent again under **Incoming calls** so Plivo
gets the new answer URL.

## Use it

1. Create or open an agent. Agents created while `VOICE_PROVIDER=kokila` use Kokila Voice. Set **Voice ID** to a
   Sarvam voice (`priya` default, `kavya`, `neha`, `ritu`, `shreya`, `rahul`, `aditya`, `rohan`, `amit`, …), then
   **Publish**.
2. **Numbers & channels → Add number** with the +91 number you rented. Kokila creates or updates the Plivo
   application `kokila_voice` and assigns the number to it.
3. **Incoming calls:** choose who answers the number, then call it.
4. **Outbound:** test calls, instant leads and campaigns dial through Plivo from the agent's number.

Agents created earlier on Retell stay on Retell; create a new agent to use Kokila Voice.

## Security

- Every Plivo callback is checked with Plivo Signature V3 (HMAC-SHA256 of the public URL, sorted form fields and
  nonce, keyed with the auth token). Unsigned or altered requests get 401.
- The media WebSocket URL carries a token signed with `VOICE_ENGINE_SECRET` that expires after 2 minutes and is bound
  to one call id. The voice service also refuses calls whose state or published agent no longer exists.
- Engine events are signed with `VOICE_ENGINE_SECRET` and pass through the normal verified, deduplicated webhook
  store (`webhook_events`).
- `/ready` lists missing setting names only, never values. Production refuses to start with `VOICE_PROVIDER=kokila`
  unless all engine settings are present and the secret is at least 32 characters.

## Limits and known issues

- **Not yet verified on a live call.** The code is tested against Plivo's documented API (mocked) and Pipecat 1.17;
  the first real call needs Manima's Plivo India account and a Sarvam key.
- Call recordings are not stored yet for Kokila Voice (Retell calls keep theirs).
- The default LLM `sarvam-105b-conversations` is chosen for low latency; Sarvam does not document tool calling for it.
  If tools misbehave in live tests, set `VOICE_ENGINE_LLM_MODEL=sarvam-105b` or `VOICE_ENGINE_LLM=openai`.
- Plivo's India outbound limit is 2 calls per second per account by default; raise it with Plivo for large campaigns.
- Plivo's hangup callback documents no hangup-cause field; unanswered calls default to "no answer" unless Plivo sends
  `HangupCauseName`.

# Security Guide

## Controls implemented
| Area | Control |
|---|---|
| Passwords | argon2id (`argon2-cffi`), min 10 chars with letters+digits, 5-failure lockout for 15 min |
| Sessions | 15-min HS256 access JWT; 14-day refresh token in httpOnly `SameSite=Strict` cookie scoped to `/api/v1/auth`, stored hashed, rotated on use; reuse revokes the whole family |
| Production config guard | App refuses to start in `production` with weak `JWT_SECRET`, default `ENCRYPTION_KEY`, mock voice provider, missing Retell key, or insecure cookies |
| Authorization | Server-side RBAC on every endpoint; tenant from validated membership; 404 for foreign ids; operators limited to assigned leads; viewers get masked numbers and no transcripts |
| Webhooks | Retell: SDK `verify` (HMAC + 5-min window). Razorpay: SDK HMAC verification. Missing/invalid → 401. No bypass flag. Raw events retained 30 days (`RAW_EVENT_RETENTION_DAYS`) |
| Outbound webhooks | Per-endpoint secret (shown once, stored encrypted), `sha256` HMAC over `timestamp.body`, HTTPS required in production |
| Secrets at rest | Provider API keys, Google tokens, webhook secrets encrypted with Fernet (`ENCRYPTION_KEY`) |
| Rate limiting | Redis fixed window on auth and webhook routes (production: fails closed with 503 if Redis is down; development: fails open with a warning) |
| Transport/headers | HTTPS via Caddy + HSTS; `X-Frame-Options: DENY`, `nosniff`, strict referrer; strict CORS list |
| Logging | JSON logs with phone/email redaction; payloads never logged |
| Audit | `audit_logs` for auth events, config changes, consent, campaigns, billing, erasure and all super-admin actions |
| Prompt injection | Guardrail system prompt (automated-identity disclosure, no invented prices/bookings, opt-out handling, knowledge treated as data); knowledge docs with injection patterns are flagged and excluded; tool args validated and clipped; privileged actions only via server-side tools |
| Privacy | Retention policies (transcripts, recordings, call events) enforced daily; contact erasure redacts call content, deletes PII/leads/consents, and keeps a suppression entry so the person is never re-dialled |

## Account security (8 Dec 2026)
| Area | Control |
|---|---|
| Two-factor login | Authenticator-app codes (RFC 6238 TOTP, 30 s, ±1 step); secret Fernet-encrypted; each code accepted once (last step stored); 10 single-use recovery codes stored as SHA-256; 5 wrong codes lock the account for 15 min like passwords; login returns a 5-minute challenge token, never a session, until the code is verified |
| Super Admin | In production, every Super Admin route requires two-factor login (`mfa_required`) |
| Password reset | `POST /auth/password/forgot` answers the same whether or not the email exists; 3 requests per email per 15 min; single-use 30-minute token stored as SHA-256; older links are cancelled by a new request; a reset signs the user out on every device and clears lockouts |
| Email | SMTP (STARTTLS on 587, SSL on 465). Development without SMTP prints the email in the API log; production refuses to start without `SMTP_HOST` and a real `SMTP_FROM` |
| Rate limiting | If Redis is unreachable, production refuses rate-limited requests with 503 (fail closed); development still allows them with a warning |

## Unified-platform controls (27 Nov 2026)
| Area | Control |
|---|---|
| Product licensing | Capability registry enforced server-side on every router, inbound routing, dispatch, metrics and assistant tools; default deny; 403 `capability_disabled` |
| Admin changes | Revision-checked, dependency-validated, reasoned and audited; platform-wide capability kill switches |
| Personal data | Assistant conversations, memory, reminders and actions scoped to tenant **and** user; personal mode has no business tools |
| Connectors | Fernet-encrypted credentials never returned by the API; connection counts only after live verification; read-only scopes by default; SSRF guard (HTTPS + public IP in production); 20 000-row cap |
| AI actions | Writes require approval bound to a SHA-256 hash of the exact arguments; tool output treated as data; tools filtered by capability and role |
| LLM | Provider/model explicit and recorded per message; no fallback model |
| Voice | Microphone muted by default; mute stops capture and discards interim text; wake phrase only in a foreground tab |
| Reports | CSV export guards against spreadsheet formula injection |

## Outbound-platform controls (1 Dec 2026)
* **API keys:**
  * format `kk_live_…`, stored as SHA-256 only, shown once;
  * scoped (`calls:write`, `calls:read`, `leads:write`, `leads:read`), revocable, rate-limited per key;
  * a revoked or unknown key returns 401 and is not attributed to any tenant.
* **API activity log:** stores method, path, status, latency, error code, idempotency key and the id of the created resource only. Request and response bodies are never stored.
* **Public `POST /calls`:**
  * enforces capability, plan or credits, caller-ID readiness, recorded consent for the purpose, do-not-call/suppression and 09:00–21:00 IST;
  * `dry_run` runs every check, then rolls back.
* **Credits:**
  * append-only ledger with a unique `(tenant, reference)`, so call charges and top-ups are idempotent;
  * top-ups and plans are activated only after Razorpay itself confirms the payment: either the signed webhook, or `/billing/verify`, which checks the checkout signature and then fetches the payment from Razorpay with the secret key (order id, `captured` status and amount must all match). A browser success callback alone never activates anything. Both paths lock the payment row, so a payment is credited once.
* **CSV exports:**
  * cells starting with `= + - @` are neutralised (spreadsheet formula injection);
  * phone numbers are masked for roles without `calls:transcript`.
* **Smart follow-ups:**
  * tenants can switch caller memory off;
  * "forget" stops agents using earlier conversations for a contact, while call records follow retention policy.

## Known gaps (tracked)
- PostgreSQL RLS not enabled (see ARCHITECTURE.md); isolation is application-level and covered by tests.
- No SSO (SAML/OIDC) yet; two-factor login is optional for workspace users (required for Super Admin in production).
- Recording storage relies on provider URLs; no Kokila object storage or signed-URL proxy yet.
- Dependency scanning runs in CI (`pip-audit`, `npm audit`, Trivy, gitleaks) — results must be reviewed on each release.
- India DPDP Act 2023 obligations (notice, consent manager, grievance officer, breach reporting) need legal review before launch.

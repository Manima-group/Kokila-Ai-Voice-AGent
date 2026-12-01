# Manima Super Admin Guide

## Creating the first Super Admin (one-time, CLI)
```bash
SUPERADMIN_PASSWORD='a-long-unique-passphrase' docker compose run --rm -e SUPERADMIN_PASSWORD api \
  python -m app.cli create-superadmin --email ops@manima.co.in
```
The email must be a real, deliverable domain (`.local` addresses are rejected because they could not sign in). Re-running the command resets the password. No default credentials exist. MFA is **not yet implemented** — protect this account and restrict who can run the CLI.

Sign in at `/login`; Super Admins without an organization land on **/admin** (Manima Super Admin).

## Console
- **Health:** database, Redis, active/suspended tenants, calls (24 h), live calls, failed webhooks, outbox dead letters, open job failures.
- **Platform outbound kill switch:** stops all outbound dialing for every tenant (audited, with reason).
- **Tenants:** plan, subscription, users, calls, compliance status; actions: Suspend/Reactivate, Approve/Reject outbound compliance, Assign plan, **Products & features**.
- **Plans & entitlements:** create/edit plans (price in paise excl. GST, minutes, limits, overage).

## Licensing products and features
**Products & features** shows every capability with its effective state and source (plan / override / not licensed / platform disabled / dependency / subscription inactive).
- **Enable / Disable** creates a tenant override; **Use plan** removes it.
- Disabling a product also disables its dependent features (reported as "Also disabled …").
- Enabling a feature whose prerequisite is off is rejected with a dependency conflict.
- Every change needs a reason, is revision-checked (another admin's concurrent edit returns a conflict) and is written to the audit log.

Examples:
| Client | Action |
|---|---|
| Calling Agent only | Disable `Business Assistant` |
| Business Assistant only | Disable `Calling Agent` |
| Both | Leave both products enabled |
| Selected enterprise features | Enable e.g. `Outbound campaigns`, `Custom assistant name`, `Web research` individually |

Plan packages (API): `PUT /api/v1/admin/plans/{code}/capabilities` with the full list of enabled keys. Platform-wide feature kill: `PUT /api/v1/admin/capabilities/{key}/control`.

Enforcement is server-side: a locked product's pages show a locked state and its APIs return `403 capability_disabled` even if a user types the URL or calls the API directly.

## Credits (pay-as-you-go)
* **Rates:** `GET/PUT /api/v1/admin/credit-rates`. The fields are:
  * `standard_per_min_minor`, `premium_per_min_minor`, `block_seconds`;
  * `number_monthly_minor`, `min_balance_to_dial_minor`, `min_topup_minor`, `low_balance_minor`.

  Defaults: Rs 5/min, Rs 6.80/min, 30-second blocks, Rs 649/number/month, Rs 5 minimum balance to dial, Rs 100 minimum top-up.
* **Grant or adjust:** `POST /api/v1/admin/tenants/{id}/credits {"amount_minor": 5000, "reason": "Welcome credits"}`. A negative amount is an adjustment. Every change is audited and appears on the tenant's statement.
* **Prepaid mode:** a tenant switches to `prepaid` in Credits & billing. They still need an active plan, which carries capabilities and concurrency.
* **Charging and blocking:** calls are charged after they end, so a long call can take the balance slightly negative. New calls are then blocked until the tenant tops up.

## Support boundaries
Super Admin views do not expose tenant transcripts, personal assistant data or credentials. Viewing a tenant's detail is itself audited.

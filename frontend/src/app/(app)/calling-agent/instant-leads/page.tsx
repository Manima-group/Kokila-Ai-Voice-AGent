"use client";

import Link from "next/link";
import { useState } from "react";

import { Badge, Empty, ErrorBox, Field, Loading, Modal, PageHeader, Table } from "@/components/ui";
import { useApi } from "@/hooks/useApi";
import { api, fmtDate } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type { Agent, LeadIntake, LeadSource, PhoneNumber } from "@/types";
import { numberForAgent } from "@/lib/numbers";

const KINDS: { value: LeadSource["kind"]; label: string; hint: string }[] = [
  { value: "website_form", label: "Website form", hint: "Post your enquiry form to Kokila from your site or form builder." },
  { value: "meta_lead_ads", label: "Meta Lead Ads", hint: "Facebook / Instagram lead forms via a Meta webhook." },
  { value: "google_sheets", label: "Google Sheets", hint: "An Apps Script sends each new row to Kokila." },
  { value: "webhook", label: "Webhook / Pabbly / n8n", hint: "Any tool that can send an HTTP POST." },
  { value: "api", label: "Custom API", hint: "Your own backend or CRM." },
];

const INTAKE_STATUS: Record<string, string> = {
  queued: "Queued for a call",
  no_consent: "Saved, not called: no consent",
  suppressed: "Saved, not called: on do-not-call list",
  called_recently: "Saved, not called: reached recently",
  duplicate: "Duplicate enquiry",
  invalid: "Invalid phone number",
  pending_fetch: "Waiting for Meta page token",
  received: "Saved (instant calling off)",
  failed: "Failed",
};

const CALL_STATUS: Record<string, string> = {
  eligible: "Waiting to dial",
  in_progress: "On a call now",
  completed: "Called",
  exhausted: "Not reached after all attempts",
  cancelled: "Opted out",
  ineligible: "Not callable",
};

function callResult(i: LeadIntake) {
  if (i.status === "queued" && i.call_status) {
    const label =
      i.call_status === "eligible" && i.last_outcome === "callback_requested"
        ? "Call-back scheduled"
        : i.call_status === "eligible" && i.call_attempts > 0
          ? "Retrying"
          : CALL_STATUS[i.call_status] ?? i.call_status;
    return (
      <span className="flex flex-wrap items-center gap-1">
        <Badge>{label}</Badge>
        {i.last_outcome && <Badge>{i.last_outcome.replaceAll("_", " ")}</Badge>}
        {i.call_status === "eligible" && i.call_attempts === 0 && i.reason && <span className="text-xs text-muted">opens at the next calling window</span>}
      </span>
    );
  }
  return (
    <span className="flex flex-wrap items-center gap-1">
      <Badge>{INTAKE_STATUS[i.status] ?? i.status}</Badge>
      {i.reason && <span className="text-xs text-muted">{i.reason.replaceAll("_", " ")}</span>}
    </span>
  );
}

function CopyBox({ label, value, secret }: { label: string; value: string; secret?: boolean }) {
  const [copied, setCopied] = useState(false);
  return (
    <div>
      <span className="label">{label}</span>
      <div className="flex gap-2">
        <code className={`input flex-1 overflow-x-auto whitespace-nowrap font-mono text-xs ${secret ? "bg-brand-50" : ""}`}>{value}</code>
        <button
          className="btn-secondary text-xs"
          onClick={async () => {
            await navigator.clipboard.writeText(value);
            setCopied(true);
            setTimeout(() => setCopied(false), 1500);
          }}
        >
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
    </div>
  );
}

function snippets(src: LeadSource, key: string) {
  const k = key || "<your intake key>";
  const curl = `curl -X POST ${src.intake_url} \\
  -H "X-Kokila-Key: ${k}" -H "Content-Type: application/json" \\
  -d '{"phone":"+919876543210","name":"Priya","consent":true,"external_id":"enquiry-123","fields":{"budget":"80L"}}'`;
  const form = `<!-- Call your server, never expose the key in browser code -->
// server (Node/Express example)
app.post("/enquiry", async (req, res) => {
  const r = await fetch("${src.intake_url}", {
    method: "POST",
    headers: { "X-Kokila-Key": process.env.KOKILA_INTAKE_KEY, "Content-Type": "application/json" },
    body: JSON.stringify({ phone: req.body.phone, name: req.body.name, consent: req.body.consent === "on", external_id: req.body.id }),
  });
  res.status(r.ok ? 200 : 502).end();
});`;
  const sheets = `// Extensions → Apps Script. Trigger: "On form submit" or "On change".
// Store the key in Project Settings → Script properties as KOKILA_KEY.
function onNewRow(e) {
  const sheet = SpreadsheetApp.getActiveSheet();
  const row = sheet.getRange(sheet.getLastRow(), 1, 1, 4).getValues()[0]; // Name | Phone | Consent | Id
  UrlFetchApp.fetch("${src.intake_url}", {
    method: "post", contentType: "application/json", muteHttpExceptions: true,
    headers: { "X-Kokila-Key": PropertiesService.getScriptProperties().getProperty("KOKILA_KEY") },
    payload: JSON.stringify({ name: row[0], phone: String(row[1]), consent: row[2] === "Yes", external_id: "sheet-" + row[3] }),
  });
}`;
  return { curl, form, sheets };
}

function SourceDetail({ src, revealedKey, onChanged }: { src: LeadSource; revealedKey: string | null; onChanged: () => void }) {
  const { can } = useAuth();
  const intakes = useApi<{ items: LeadIntake[]; total: number }>(`/lead-sources/${src.id}/intakes?limit=50`, { refetchInterval: 5000 });
  const [tab, setTab] = useState<"curl" | "form" | "sheets">("curl");
  const [error, setError] = useState<unknown>(null);
  const [key, setKey] = useState<string | null>(revealedKey);
  const [token, setToken] = useState("");
  const sn = snippets(src, key ?? "");
  const run = async (fn: () => Promise<void>) => {
    setError(null);
    try {
      await fn();
      onChanged();
    } catch (e) {
      setError(e);
    }
  };
  return (
    <div className="min-w-0 space-y-4">
      <ErrorBox error={error} />
      <div className="card space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="flex-1 font-semibold">{src.name}</h2>
          <Badge>{src.status}</Badge>
          {src.campaign_id && (
            <Link className="btn-secondary text-xs" href={`/calling-agent/campaigns/${src.campaign_id}`}>
              Call queue: {src.campaign_status}
            </Link>
          )}
          {can("campaigns:write") && (
            <>
              <button className="btn-secondary text-xs" onClick={() => window.confirm("Rotate the key? The old key stops working immediately.") && run(async () => setKey((await api<LeadSource>(`/lead-sources/${src.id}/rotate-key`, { method: "POST" })).intake_key ?? null))}>
                Rotate key
              </button>
              <button className="btn-secondary text-xs" onClick={() => run(async () => void (await api(`/lead-sources/${src.id}`, { method: "PATCH", body: { status: src.status === "active" ? "disabled" : "active" } })))}>
                {src.status === "active" ? "Disable" : "Enable"}
              </button>
            </>
          )}
        </div>
        {src.campaign_status === "paused" && (
          <p className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900">The call queue is paused ({src.campaign_pause_reason ?? "manual"}). New enquiries are saved and will be called when you resume it.</p>
        )}
        {key ? (
          <div className="rounded-lg border border-brand-200 bg-brand-50 p-3">
            <p className="mb-2 text-xs font-medium text-brand-700">Copy this key now. For security it is shown only once.</p>
            <CopyBox label="Intake key" value={key} secret />
          </div>
        ) : (
          <p className="text-xs text-muted">Key starts with <code className="font-mono">{src.key_prefix}…</code>. Rotate it if you have lost it.</p>
        )}
        <CopyBox label="Intake URL (POST)" value={src.intake_url} />
        <p className="text-xs text-muted">
          Consent recorded for purpose <b>{src.purpose}</b> with your wording: “{src.consent_text}”. Enquiries without <code>consent: true</code> are saved as leads but never called.
        </p>
      </div>

      {src.kind === "meta_lead_ads" && src.meta && (
        <div className="card space-y-3">
          <h3 className="font-semibold">Connect Meta Lead Ads</h3>
          <ol className="list-decimal space-y-1 pl-5 text-sm text-muted">
            <li>In your Meta app → Webhooks → Page, subscribe to the <code>leadgen</code> field with the callback URL and verify token below.</li>
            <li>Add a Page access token with <code>leads_retrieval</code> permission so Kokila can read each lead.</li>
          </ol>
          <CopyBox label="Callback URL" value={src.meta.webhook_url} />
          <CopyBox label="Verify token" value={src.meta.verify_token} />
          <div className="flex flex-wrap gap-2 text-xs">
            <Badge>{src.meta.app_secret_set ? "App secret set" : "App secret missing"}</Badge>
            <Badge>{src.meta.page_access_token_set ? "Page token set" : "Page token missing"}</Badge>
          </div>
          {can("campaigns:write") && (
            <div className="flex items-end gap-2">
              <Field label="Page access token"><input className="input" type="password" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" /></Field>
              <button className="btn-secondary" disabled={!token} onClick={() => run(async () => { await api(`/lead-sources/${src.id}`, { method: "PATCH", body: { meta_page_access_token: token } }); setToken(""); })}>Save</button>
            </div>
          )}
        </div>
      )}

      {src.kind !== "meta_lead_ads" && (
        <div className="card">
          <div className="mb-3 flex gap-2 text-sm" role="tablist">
            {(["curl", "form", "sheets"] as const).map((t) => (
              <button key={t} role="tab" aria-selected={tab === t} className={tab === t ? "btn-primary text-xs" : "btn-secondary text-xs"} onClick={() => setTab(t)}>
                {t === "curl" ? "cURL / Pabbly / n8n" : t === "form" ? "Website form" : "Google Sheets"}
              </button>
            ))}
          </div>
          <pre className="overflow-x-auto rounded-lg bg-zinc-900 p-3 text-xs text-zinc-100"><code>{sn[tab]}</code></pre>
        </div>
      )}

      <div>
        <h3 className="mb-2 font-semibold">Recent enquiries {intakes.data ? <span className="text-sm font-normal text-muted">({intakes.data.total})</span> : null}</h3>
        {intakes.isLoading ? <Loading /> : intakes.data?.items.length ? (
          <Table head={["Received", "Name", "Phone", "Consent", "Result"]}>
            {intakes.data.items.map((i) => (
              <tr key={i.id}>
                <td className="td">{fmtDate(i.created_at)}</td>
                <td className="td">{i.name ?? "—"}</td>
                <td className="td font-mono text-xs">{i.phone_e164 ?? "—"}</td>
                <td className="td">{i.consent_given ? "Yes" : "No"}</td>
                <td className="td">{callResult(i)}</td>
              </tr>
            ))}
          </Table>
        ) : <Empty title="No enquiries yet" body="Send a test lead with the cURL example to see it here within seconds." />}
      </div>
    </div>
  );
}

function CreateModal({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (s: LeadSource) => void }) {
  const agents = useApi<Agent[]>("/agents");
  const numbers = useApi<PhoneNumber[]>("/phone-numbers");
  const [f, setF] = useState({
    name: "",
    kind: "website_form" as LeadSource["kind"],
    purpose: "sales",
    consent_text: "I agree to receive a call from the company about my enquiry.",
    instant_call: true,
    agent_id: "",
    from_phone_number_id: "",
    window_start: "09:00",
    window_end: "21:00",
    max_attempts: 3,
    retry_delay_minutes: 30,
    meta_page_id: "",
    meta_app_secret: "",
  });
  const [error, setError] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);
  const submit = async () => {
    setError(null);
    setSaving(true);
    try {
      const body: Record<string, unknown> = { ...f };
      if (f.kind !== "meta_lead_ads") {
        delete body.meta_page_id;
        delete body.meta_app_secret;
      }
      if (!f.instant_call) {
        delete body.agent_id;
        delete body.from_phone_number_id;
      }
      onCreated(await api<LeadSource>("/lead-sources", { method: "POST", body }));
    } catch (e) {
      setError(e);
    } finally {
      setSaving(false);
    }
  };
  const kind = KINDS.find((k) => k.value === f.kind);
  return (
    <Modal open={open} title="New lead source" onClose={onClose}>
      <div className="space-y-3">
        <ErrorBox error={error} />
        <Field label="Name"><input className="input" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="e.g. Website enquiry form" /></Field>
        <Field label="Where do the leads come from?" hint={kind?.hint}>
          <select className="input" value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value as LeadSource["kind"] })}>
            {KINDS.map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
          </select>
        </Field>
        {f.kind === "meta_lead_ads" && (
          <div className="grid grid-cols-2 gap-3">
            <Field label="Facebook Page ID"><input className="input" value={f.meta_page_id} onChange={(e) => setF({ ...f, meta_page_id: e.target.value })} /></Field>
            <Field label="Meta app secret"><input className="input" type="password" autoComplete="off" value={f.meta_app_secret} onChange={(e) => setF({ ...f, meta_app_secret: e.target.value })} /></Field>
          </div>
        )}
        <Field label="Consent wording on your form" hint="Recorded as evidence with each enquiry. Must match what the customer sees.">
          <textarea className="input" rows={2} value={f.consent_text} onChange={(e) => setF({ ...f, consent_text: e.target.value })} />
        </Field>
        <Field label="Consent purpose"><input className="input" value={f.purpose} onChange={(e) => setF({ ...f, purpose: e.target.value })} /></Field>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={f.instant_call} onChange={(e) => setF({ ...f, instant_call: e.target.checked })} />
          Call new enquiries instantly (within about 30 seconds, during calling hours)
        </label>
        {f.instant_call && (
          <>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Agent">
                <select className="input" value={f.agent_id} onChange={(e) => setF({ ...f, agent_id: e.target.value, from_phone_number_id: numberForAgent(numbers.data, e.target.value)?.id ?? f.from_phone_number_id })}>
                  <option value="">Select…</option>
                  {agents.data?.filter((a) => a.status === "published").map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
                </select>
              </Field>
              <Field label="Caller ID">
                <select className="input" value={f.from_phone_number_id} onChange={(e) => setF({ ...f, from_phone_number_id: e.target.value })}>
                  <option value="">Select…</option>
                  {numbers.data?.filter((n) => n.outbound_enabled).map((n) => <option key={n.id} value={n.id}>{n.e164}</option>)}
                </select>
              </Field>
              <Field label="Call from"><input className="input" value={f.window_start} onChange={(e) => setF({ ...f, window_start: e.target.value })} /></Field>
              <Field label="Call until"><input className="input" value={f.window_end} onChange={(e) => setF({ ...f, window_end: e.target.value })} /></Field>
              <Field label="Attempts"><input className="input" type="number" min={1} max={5} value={f.max_attempts} onChange={(e) => setF({ ...f, max_attempts: Number(e.target.value) })} /></Field>
              <Field label="Retry after (min)"><input className="input" type="number" min={15} value={f.retry_delay_minutes} onChange={(e) => setF({ ...f, retry_delay_minutes: Number(e.target.value) })} /></Field>
            </div>
            <p className="text-xs text-muted">Calls are always limited to 9 AM–9 PM IST. Enquiries arriving later are called when the window opens.</p>
          </>
        )}
        <div className="flex justify-end gap-2 pt-2">
          <button className="btn-secondary" onClick={onClose}>Cancel</button>
          <button className="btn-primary" disabled={saving || f.name.length < 2} onClick={submit}>{saving ? "Creating…" : "Create source"}</button>
        </div>
      </div>
    </Modal>
  );
}

export default function InstantLeads() {
  const { can } = useAuth();
  const q = useApi<LeadSource[]>("/lead-sources");
  const [selected, setSelected] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [revealed, setRevealed] = useState<{ id: string; key: string } | null>(null);
  const current = q.data?.find((s) => s.id === (selected ?? q.data?.[0]?.id));
  return (
    <div>
      <PageHeader
        title="Instant leads"
        subtitle="Call every new enquiry within seconds: website forms, Meta Lead Ads, Google Sheets or any webhook."
        actions={can("campaigns:write") && <button className="btn-primary" onClick={() => setCreating(true)}>New lead source</button>}
      />
      {q.isLoading ? <Loading /> : q.error ? <ErrorBox error={q.error} /> : q.data?.length ? (
        <div className="grid gap-4 lg:grid-cols-[260px_1fr]">
          <nav className="space-y-1" aria-label="Lead sources">
            {q.data.map((s) => (
              <button key={s.id} onClick={() => setSelected(s.id)}
                className={`w-full rounded-lg border px-3 py-2 text-left text-sm ${current?.id === s.id ? "border-brand-300 bg-brand-50" : "border-line hover:bg-panel"}`}>
                <div className="font-medium">{s.name}</div>
                <div className="text-xs text-muted">{KINDS.find((k) => k.value === s.kind)?.label} · {s.last_received_at ? `last lead ${fmtDate(s.last_received_at)}` : "no leads yet"}</div>
              </button>
            ))}
          </nav>
          {current && <SourceDetail key={current.id} src={current} revealedKey={revealed?.id === current.id ? revealed.key : null} onChanged={() => q.refetch()} />}
        </div>
      ) : (
        <Empty title="No lead sources yet" body="Create a source, paste its key into your form or tool, and Kokila will call new enquiries automatically." />
      )}
      {creating && (
        <CreateModal open={creating} onClose={() => setCreating(false)} onCreated={(s) => { setCreating(false); setRevealed({ id: s.id, key: s.intake_key ?? "" }); setSelected(s.id); q.refetch(); }} />
      )}
    </div>
  );
}

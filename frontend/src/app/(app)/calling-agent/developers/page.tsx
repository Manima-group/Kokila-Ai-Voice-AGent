"use client";

import Link from "next/link";
import { useState } from "react";

import { Badge, Empty, ErrorBox, Field, Modal, PageHeader, Table } from "@/components/ui";
import { useApi } from "@/hooks/useApi";
import { api, fmtDate } from "@/lib/api";
import { useAuth } from "@/lib/auth";

type Overview = { base_url: string; api_keys: number; webhook_endpoints: number; requests_30d: number; errors_30d: number; scopes: string[] };
type Key = { id: string; name: string; prefix: string; scopes: string[]; status: string; last_used_at: string | null; created_at: string; secret?: string };
type Log = { id: string; method: string; path: string; status_code: number; duration_ms: number; error_code: string | null; created_at: string };

function quickstart(base: string, lang: "curl" | "node" | "python") {
  if (lang === "curl")
    return `curl ${base}/me \\
  -H "Authorization: Bearer $KOKILA_API_KEY"

# Check everything without dialling anyone (dry_run: true)
curl ${base}/calls \\
  -H "Authorization: Bearer $KOKILA_API_KEY" \\
  -H "Content-Type: application/json" \\
  -H "Idempotency-Key: order-1042" \\
  -d '{
    "agent_id": "AGENT_ID",
    "phone": "+91XXXXXXXXXX",
    "name": "Ravi",
    "consent": { "source": "web_form", "evidence": "Form #42, 10:02 IST" },
    "variables": { "course": "MBA" },
    "dry_run": true
  }'`;
  if (lang === "node")
    return `const res = await fetch("${base}/calls", {
  method: "POST",
  headers: {
    Authorization: \`Bearer \${process.env.KOKILA_API_KEY}\`,
    "Content-Type": "application/json",
    "Idempotency-Key": "order-1042",
  },
  body: JSON.stringify({
    agent_id: "AGENT_ID",
    phone: "+91XXXXXXXXXX",
    consent: { source: "web_form", evidence: "Form #42" },
    dry_run: true,
  }),
});
console.log(await res.json());`;
  return `import os, requests

r = requests.post(
    "${base}/calls",
    headers={"Authorization": f"Bearer {os.environ['KOKILA_API_KEY']}", "Idempotency-Key": "order-1042"},
    json={"agent_id": "AGENT_ID", "phone": "+91XXXXXXXXXX",
          "consent": {"source": "web_form", "evidence": "Form #42"}, "dry_run": True},
    timeout=15,
)
print(r.status_code, r.json())`;
}

export default function Developers() {
  const { can } = useAuth();
  const [tab, setTab] = useState<"overview" | "keys" | "activity">("overview");
  const [lang, setLang] = useState<"curl" | "node" | "python">("curl");
  const [result, setResult] = useState<"all" | "succeeded" | "errors">("all");
  const ov = useApi<Overview>("/developers/overview");
  const keys = useApi<Key[]>(tab === "keys" ? "/developers/keys" : null);
  const logs = useApi<{ items: Log[]; total: number }>(tab === "activity" ? `/developers/activity?result=${result}` : null, { refetchInterval: 10000 });
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [secret, setSecret] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const base = ov.data?.base_url ?? "";
  const create = async () => {
    setError(null);
    try {
      const k = await api<Key>("/developers/keys", { method: "POST", body: { name } });
      setSecret(k.secret ?? null);
      setCreating(false);
      setName("");
      keys.refetch();
      ov.refetch();
    } catch (e) {
      setError(e);
    }
  };
  const revoke = async (id: string) => {
    if (!window.confirm("Revoke this key? Systems using it stop working immediately.")) return;
    try {
      await api(`/developers/keys/${id}/revoke`, { method: "POST" });
      keys.refetch();
      ov.refetch();
    } catch (e) {
      setError(e);
    }
  };
  return (
    <div>
      <PageHeader title="Developers" subtitle="Use your AI employees from your own systems: CRM, n8n, Make, Zapier or your backend."
        actions={<a className="btn-secondary" href="/api/docs" target="_blank" rel="noreferrer">API documentation</a>} />
      <ErrorBox error={error} />
      {secret && (
        <div className="mb-4 rounded-lg border border-brand-200 bg-brand-50 p-3 text-sm">
          <b>Copy your new key now.</b> For security it is shown only once.
          <div className="mt-2 flex gap-2"><code className="input flex-1 overflow-x-auto font-mono text-xs">{secret}</code><button className="btn-secondary" onClick={() => navigator.clipboard.writeText(secret)}>Copy</button><button className="btn-secondary" onClick={() => setSecret(null)}>Done</button></div>
        </div>
      )}
      <div className="mb-4 flex gap-4 border-b border-line text-sm" role="tablist">
        {([["overview", "Overview"], ["keys", "API keys"], ["activity", "API activity"]] as const).map(([k, label]) => (
          <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)} className={`-mb-px border-b-2 px-1 pb-2 ${tab === k ? "border-brand-600 font-medium text-brand-700" : "border-transparent text-muted"}`}>{label}</button>
        ))}
        <Link href="/calling-agent/automations" className="-mb-px border-b-2 border-transparent px-1 pb-2 text-muted hover:text-ink">Webhooks →</Link>
      </div>
      {tab === "overview" && (
        <div className="grid gap-4 lg:grid-cols-3">
          <div className="space-y-4 lg:col-span-2">
            <section className="card">
              <h2 className="font-semibold">Use your AI employees from anywhere</h2>
              <p className="mt-1 text-sm text-muted">Place calls from your systems and get every outcome back by webhook. API calls follow the same rules as everything else: your caller ID, recorded consent, the do-not-call list, 9 AM–9 PM IST, and your plan or credits.</p>
              <ol className="mt-3 divide-y divide-line text-sm">
                <li className="flex items-center justify-between py-2"><span><b>1.</b> Create an API key</span>{can("integrations:write") && <button className="btn-secondary text-xs" onClick={() => { setTab("keys"); setCreating(true); }}>Create key →</button>}</li>
                <li className="flex items-center justify-between py-2"><span><b>2.</b> Make your first request: <code>GET /me</code>, then a <code>dry_run</code> call</span><button className="btn-secondary text-xs" onClick={() => setTab("activity")}>See activity →</button></li>
                <li className="flex items-center justify-between py-2"><span><b>3.</b> Receive results by webhook (<code>call.analyzed</code> has the summary and captured details)</span><Link className="btn-secondary text-xs" href="/calling-agent/automations">Add endpoint →</Link></li>
              </ol>
            </section>
            <section className="overflow-hidden rounded-xl bg-zinc-900 text-zinc-100">
              <div className="flex items-center gap-2 border-b border-white/10 px-3 py-2 text-xs">
                {(["curl", "node", "python"] as const).map((l) => <button key={l} className={`rounded px-2 py-1 ${lang === l ? "bg-white/15" : "text-white/60"}`} onClick={() => setLang(l)}>{l === "curl" ? "cURL" : l === "node" ? "Node" : "Python"}</button>)}
                <button className="ml-auto text-white/70 hover:text-white" onClick={() => navigator.clipboard.writeText(quickstart(base, lang))}>Copy</button>
              </div>
              <pre className="overflow-x-auto p-4 text-xs"><code>{quickstart(base, lang)}</code></pre>
            </section>
          </div>
          <aside className="space-y-4">
            <div className="card"><h3 className="text-sm font-semibold">Base URL</h3><code className="mt-2 block break-all rounded bg-panel px-2 py-1.5 text-xs">{base}</code><p className="mt-2 text-xs text-muted">Bearer auth with your key. Send <code>Idempotency-Key</code> on writes. JSON in, JSON out.</p></div>
            <div className="card grid grid-cols-2 gap-3 text-sm">
              <div><div className="text-xs text-muted">API keys</div><b>{ov.data?.api_keys ?? "—"}</b></div>
              <div><div className="text-xs text-muted">Webhook endpoints</div><b>{ov.data?.webhook_endpoints ?? "—"}</b></div>
              <div><div className="text-xs text-muted">Requests · 30 days</div><b>{ov.data?.requests_30d ?? "—"}</b></div>
              <div><div className="text-xs text-muted">Errors · 30 days</div><b>{ov.data?.errors_30d ?? "—"}</b></div>
            </div>
            <div className="card text-sm"><h3 className="font-semibold">Endpoints</h3>
              <ul className="mt-2 space-y-1 font-mono text-xs"><li>GET /me</li><li>GET /agents</li><li>POST /calls</li><li>GET /calls/&#123;request_id&#125;</li><li>POST /intake/leads <span className="font-sans text-muted">(lead-source key)</span></li></ul>
              <a className="mt-2 inline-block text-brand-700 hover:underline" href="/api/v1/openapi.json" target="_blank" rel="noreferrer">OpenAPI specification →</a>
            </div>
          </aside>
        </div>
      )}
      {tab === "keys" && (
        <div>
          {can("integrations:write") && <div className="mb-3 flex justify-end"><button className="btn-primary" onClick={() => setCreating(true)}>Create key</button></div>}
          {keys.data?.length ? (
            <Table head={["Name", "Key", "Scopes", "Last used", "Status", ""]}>
              {keys.data.map((k) => (
                <tr key={k.id}>
                  <td className="td font-medium">{k.name}</td>
                  <td className="td font-mono text-xs">{k.prefix}…</td>
                  <td className="td text-xs">{k.scopes.join(", ")}</td>
                  <td className="td">{fmtDate(k.last_used_at)}</td>
                  <td className="td"><Badge>{k.status}</Badge></td>
                  <td className="td">{k.status === "active" && can("integrations:write") && <button className="btn-danger text-xs" onClick={() => revoke(k.id)}>Revoke</button>}</td>
                </tr>
              ))}
            </Table>
          ) : <Empty title="No API keys yet" body="Keys let your server or automation tool act for this organisation." />}
        </div>
      )}
      {tab === "activity" && (
        <div>
          <p className="mb-3 text-sm text-muted">Every request made with your keys, newest first. Request bodies are never stored.</p>
          <div className="mb-3 flex rounded-lg border border-line bg-white p-0.5 text-sm" role="group">
            {(["all", "succeeded", "errors"] as const).map((r) => <button key={r} className={`rounded-md px-3 py-1.5 capitalize ${result === r ? "bg-brand-50 font-medium text-brand-700" : "text-muted"}`} onClick={() => setResult(r)}>{r}</button>)}
          </div>
          {logs.data?.items.length ? (
            <Table head={["When", "Request", "Status", "Error", "Time"]}>
              {logs.data.items.map((l) => (
                <tr key={l.id}>
                  <td className="td">{fmtDate(l.created_at)}</td>
                  <td className="td font-mono text-xs">{l.method} {l.path.replace("/api/v1/public", "")}</td>
                  <td className="td"><Badge tone={l.status_code < 400 ? "green" : "red"}>{l.status_code}</Badge></td>
                  <td className="td text-xs">{l.error_code ?? ""}</td>
                  <td className="td">{l.duration_ms} ms</td>
                </tr>
              ))}
            </Table>
          ) : <Empty title="No requests yet" body="Requests made with your API keys show up here within a few seconds." />}
        </div>
      )}
      <Modal open={creating} title="Create API key" onClose={() => setCreating(false)}>
        <div className="space-y-3">
          <Field label="Name" hint="Where it will be used, e.g. 'Zoho CRM' or 'n8n'"><input className="input" value={name} onChange={(e) => setName(e.target.value)} /></Field>
          <p className="text-xs text-muted">Scopes: {ov.data?.scopes.join(", ")}. Keep keys on your server; never put them in browser or app code.</p>
          <div className="flex justify-end gap-2"><button className="btn-secondary" onClick={() => setCreating(false)}>Cancel</button><button className="btn-primary" disabled={name.length < 2} onClick={create}>Create</button></div>
        </div>
      </Modal>
    </div>
  );
}

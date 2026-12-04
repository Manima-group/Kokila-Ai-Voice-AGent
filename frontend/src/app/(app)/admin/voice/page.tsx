"use client";

import Link from "next/link";
import { useState } from "react";

import { Badge, ErrorBox, Field, Loading, Modal, PageHeader, Table } from "@/components/ui";
import { useApi } from "@/hooks/useApi";
import { api, fmtINR } from "@/lib/api";
import { useAuth } from "@/lib/auth";

type Setup = { voice_provider: string; missing: string[]; webhook_url?: string; tokened_webhook_url?: string; runtime_agent?: Record<string, unknown> & { workspace_secret: { name: string; value: string } } };
type Stock = {
  id: string; e164: string; number_type: string; region: string | null; connection_id: string | null; line_app_id: string | null; line_app_version: number | null;
  line_ready: boolean; monthly_fee_minor: number; status: string; tenant: { id: string; name: string } | null; deployment_status: string | null; sync_error: string | null;
};
const EMPTY = { e164: "", number_type: "service", region: "", line_app_id: "", line_app_version: "", monthly_fee: "" };

export default function VoicePlatform() {
  const { me } = useAuth();
  const setup = useApi<Setup>(me?.is_superadmin ? "/admin/voice" : null);
  const stock = useApi<Stock[]>(me?.is_superadmin ? "/admin/numbers" : null);
  const [form, setForm] = useState<typeof EMPTY | null>(null);
  const [edit, setEdit] = useState<Stock | null>(null);
  const [line, setLine] = useState<unknown>(null);
  const [error, setError] = useState<unknown>(null);
  if (!me?.is_superadmin) return <ErrorBox error={new Error("Super admin access required")} />;

  const run = async (fn: () => Promise<unknown>) => {
    setError(null);
    try {
      await fn();
      stock.refetch();
      return true;
    } catch (e) {
      setError(e);
      return false;
    }
  };
  const num = (v: string) => (v.trim() ? Number(v) : null);

  return (
    <div>
      <PageHeader title="Voice platform" subtitle="Sarvam runs the calls behind Kokila. Workspaces never see this page or Sarvam."
        actions={<Link className="btn-secondary" href="/admin">Back to Super Admin</Link>} />
      <ErrorBox error={error ?? setup.error} />
      {setup.isLoading ? <Loading /> : setup.data && (
        <div className="card space-y-3 text-sm">
          <div className="flex items-center gap-2">Provider: <Badge>{setup.data.voice_provider}</Badge>
            {setup.data.missing.length ? <Badge tone="red">missing {setup.data.missing.join(", ")}</Badge> : setup.data.voice_provider === "sarvam" && <Badge tone="green">configured</Badge>}
          </div>
          {setup.data.webhook_url && (
            <>
              <div><span className="text-muted">Sarvam webhook URL (Settings → Webhooks):</span> <code className="break-all">{setup.data.webhook_url}</code></div>
              {setup.data.runtime_agent && (
                <>
                  <div><span className="text-muted">Sarvam workspace secret <b>{setup.data.runtime_agent.workspace_secret.name}</b>:</span> <code className="break-all">{setup.data.runtime_agent.workspace_secret.value}</code></div>
                  <details>
                    <summary className="cursor-pointer font-medium">Runtime agent to build once in Sarvam (instructions, variables, tools)</summary>
                    <pre className="mt-2 max-h-96 overflow-auto whitespace-pre-wrap rounded bg-panel p-3 text-xs">{JSON.stringify({ ...setup.data.runtime_agent, workspace_secret: undefined }, null, 2)}</pre>
                  </details>
                </>
              )}
            </>
          )}
        </div>
      )}
      <div className="mt-6 mb-2 flex items-center justify-between">
        <h2 className="font-semibold">Number store</h2>
        <button className="btn-primary" onClick={() => setForm(EMPTY)}>Add number</button>
      </div>
      {stock.isLoading ? <Loading /> : (
        <Table head={["Number", "Line agent", "Rent / 30 days", "Status", "Workspace", "Line", ""]}>
          {stock.data?.map((n) => (
            <tr key={n.id}>
              <td className="td font-mono">{n.e164}<div className="text-xs text-muted">{n.number_type}{n.region ? ` · ${n.region}` : ""}</div></td>
              <td className="td">{n.line_ready ? <span className="font-mono text-xs">{n.line_app_id} v{n.line_app_version}</span> : <Badge tone="orange">not set up</Badge>}</td>
              <td className="td">{fmtINR(n.monthly_fee_minor)}</td>
              <td className="td"><Badge>{n.status}</Badge></td>
              <td className="td">{n.tenant?.name ?? "—"}</td>
              <td className="td">{n.deployment_status ? <Badge>{n.deployment_status}</Badge> : "—"}{n.sync_error && <div className="text-xs text-red-600">{n.sync_error}</div>}</td>
              <td className="td space-x-2 whitespace-nowrap">
                <button className="btn-secondary" onClick={() => run(async () => setLine(await api(`/admin/numbers/${n.id}/line-setup`)))}>Line setup</button>
                <button className="btn-secondary" onClick={() => setEdit(n)}>Edit</button>
              </td>
            </tr>
          ))}
        </Table>
      )}
      <Modal open={!!form} title="Add a number to the store" onClose={() => setForm(null)}>
        {form && (
          <div className="space-y-3">
            <p className="text-sm text-muted">Buy or connect the number in Sarvam first (Deploy → Phone Numbers), then add it here.</p>
            <Field label="Number"><input className="input" value={form.e164} onChange={(e) => setForm({ ...form, e164: e.target.value })} placeholder="+91 80 4123 4567" /></Field>
            <Field label="Type"><select className="input" value={form.number_type} onChange={(e) => setForm({ ...form, number_type: e.target.value })}><option value="service">Service / transactional</option><option value="promotional">Promotional</option><option value="other">Other</option></select></Field>
            <Field label="Region"><input className="input" value={form.region} onChange={(e) => setForm({ ...form, region: e.target.value })} placeholder="Bengaluru" /></Field>
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Line agent ID (Sarvam)" hint="Clone of kokila-runtime; see Line setup"><input className="input font-mono" value={form.line_app_id} onChange={(e) => setForm({ ...form, line_app_id: e.target.value })} /></Field>
              <Field label="Line agent version"><input className="input" type="number" value={form.line_app_version} onChange={(e) => setForm({ ...form, line_app_version: e.target.value })} /></Field>
            </div>
            <Field label="Rent per 30 days (₹)" hint="Blank = platform default"><input className="input" type="number" value={form.monthly_fee} onChange={(e) => setForm({ ...form, monthly_fee: e.target.value })} /></Field>
            <button className="btn-primary" onClick={async () => {
              const ok = await run(() => api("/admin/numbers", { method: "POST", body: {
                e164: form.e164, number_type: form.number_type, region: form.region || null, line_app_id: form.line_app_id || null,
                line_app_version: num(form.line_app_version), monthly_fee_minor: form.monthly_fee ? Math.round(Number(form.monthly_fee) * 100) : null,
              } }));
              if (ok) setForm(null);
            }}>Add to store</button>
          </div>
        )}
      </Modal>
      <Modal open={!!edit} title={`Edit ${edit?.e164 ?? ""}`} onClose={() => setEdit(null)}>
        {edit && (
          <div className="space-y-3">
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Line agent ID (Sarvam)"><input className="input font-mono" value={edit.line_app_id ?? ""} onChange={(e) => setEdit({ ...edit, line_app_id: e.target.value || null })} /></Field>
              <Field label="Line agent version"><input className="input" type="number" value={edit.line_app_version ?? ""} onChange={(e) => setEdit({ ...edit, line_app_version: e.target.value ? Number(e.target.value) : null })} /></Field>
            </div>
            <Field label="Rent per 30 days (₹)"><input className="input" type="number" value={edit.monthly_fee_minor / 100} onChange={(e) => setEdit({ ...edit, monthly_fee_minor: Math.round(Number(e.target.value) * 100) })} /></Field>
            {edit.status !== "assigned" && (
              <Field label="Status"><select className="input" value={edit.status} onChange={(e) => setEdit({ ...edit, status: e.target.value })}><option value="available">Available</option><option value="retired">Retired</option></select></Field>
            )}
            <button className="btn-primary" onClick={async () => {
              const ok = await run(() => api(`/admin/numbers/${edit.id}`, { method: "PATCH", body: {
                line_app_id: edit.line_app_id, line_app_version: edit.line_app_version, monthly_fee_minor: edit.monthly_fee_minor,
                ...(edit.status !== "assigned" ? { status: edit.status } : {}),
              } }));
              if (ok) setEdit(null);
            }}>Save</button>
          </div>
        )}
      </Modal>
      <Modal open={!!line} title="Line agent setup (in Sarvam)" onClose={() => setLine(null)}>
        <p className="mb-2 text-sm text-muted">Clone kokila-runtime in Sarvam (or ask Claude with Sarvam&apos;s MCP server), add this on-start tool, publish, then enter the agent ID and version here.</p>
        <pre className="max-h-96 overflow-auto whitespace-pre-wrap rounded bg-panel p-3 text-xs">{JSON.stringify(line, null, 2)}</pre>
      </Modal>
    </div>
  );
}

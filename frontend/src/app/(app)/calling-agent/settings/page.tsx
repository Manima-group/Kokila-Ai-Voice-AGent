"use client";

import Link from "next/link";
import { useState } from "react";

import { Empty, ErrorBox, Loading, PageHeader, Table } from "@/components/ui";
import { useApi } from "@/hooks/useApi";
import { api, fmtDate } from "@/lib/api";
import { useAuth } from "@/lib/auth";

type Settings = { smart_followups: boolean; default_language: string; business_name: string };
type Remembered = { items: { contact_id: string; name: string | null; phone: string; calls: number; last_call_at: string; last_summary: string | null }[]; total: number };
const LANGS: Record<string, string> = { en: "English", hi: "Hindi", te: "Telugu", ta: "Tamil", kn: "Kannada", ml: "Malayalam", mr: "Marathi" };

export default function CallingSettings() {
  const { can } = useAuth();
  const s = useApi<Settings>("/workspace/calling-settings");
  const rc = useApi<Remembered>("/workspace/remembered-callers");
  const [error, setError] = useState<unknown>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const save = async (body: Partial<Settings>) => {
    setError(null);
    setMsg(null);
    try {
      await api("/workspace/calling-settings", { method: "PATCH", body });
      s.refetch();
      setMsg("Saved");
    } catch (e) {
      setError(e);
    }
  };
  const forget = async (id: string, label: string) => {
    if (!window.confirm(`Forget earlier conversations with ${label}? Your employees will treat them as a new caller. Call records stay in Conversations.`)) return;
    try {
      await api(`/workspace/remembered-callers/${id}/forget`, { method: "POST" });
      rc.refetch();
    } catch (e) {
      setError(e);
    }
  };
  if (s.isLoading || !s.data) return s.error ? <ErrorBox error={s.error} /> : <Loading />;
  const editable = can("tenant:write");
  return (
    <div className="max-w-4xl">
      <PageHeader title="Calling settings" subtitle="How your AI employees speak, remember and follow up." />
      <ErrorBox error={error} />
      {msg && <div className="mb-3 rounded-lg bg-green-50 px-4 py-2 text-sm text-green-700">{msg}</div>}
      <section className="card space-y-4">
        <div className="flex flex-wrap items-end gap-6">
          <div>
            <span className="label">Business name</span>
            <div className="text-sm">{s.data.business_name} <Link className="ml-1 text-brand-700 hover:underline" href="/settings">Change</Link></div>
            <p className="text-xs text-muted">Your employees introduce themselves with it.</p>
          </div>
          <label className="text-sm"><span className="label">Default language</span>
            <select className="input w-56" disabled={!editable} value={s.data.default_language} onChange={(e) => save({ default_language: e.target.value })}>
              {Object.entries(LANGS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
            <span className="mt-1 block text-xs text-muted">Used for new employees and setup screens.</span>
          </label>
        </div>
        <div className="flex items-start justify-between gap-4 border-t border-line pt-4">
          <div>
            <div className="font-medium">Smart follow-ups</div>
            <p className="mt-1 text-sm text-muted">
              Two linked abilities, on or off together. Your employees <b>remember callers</b>: they greet a returning customer by name and continue from the last conversation. They also <b>pick up call-backs</b>: when someone your employee called rings that number back, the same employee answers with everything it already knows. Turning this off stops both for future calls.
            </p>
          </div>
          <label className="mt-1 inline-flex cursor-pointer items-center">
            <input type="checkbox" className="peer sr-only" disabled={!editable} checked={s.data.smart_followups} onChange={(e) => save({ smart_followups: e.target.checked })} aria-label="Smart follow-ups" />
            <span className="h-6 w-11 rounded-full bg-zinc-300 transition after:ml-0.5 after:mt-0.5 after:block after:h-5 after:w-5 after:rounded-full after:bg-white after:transition peer-checked:bg-brand-600 peer-checked:after:translate-x-5" />
          </label>
        </div>
      </section>
      <section className="mt-6">
        <h2 className="mb-1 font-semibold">Remembered callers</h2>
        <p className="mb-3 text-sm text-muted">People your employees will recognise. Forget anyone who asks; their call records stay for your retention period.</p>
        {rc.data?.items.length ? (
          <Table head={["Caller", "Calls", "Last call", "What the employee remembers", ""]}>
            {rc.data.items.map((r) => (
              <tr key={r.contact_id}>
                <td className="td"><Link className="text-brand-700 hover:underline" href={`/calling-agent/contacts/${r.contact_id}`}>{r.name ?? r.phone}</Link><div className="font-mono text-xs text-muted">{r.phone}</div></td>
                <td className="td">{r.calls}</td>
                <td className="td">{fmtDate(r.last_call_at)}</td>
                <td className="td max-w-md text-xs">{r.last_summary}</td>
                <td className="td">{can("contacts:write") && <button className="btn-secondary text-xs" onClick={() => forget(r.contact_id, r.name ?? r.phone)}>Forget</button>}</td>
              </tr>
            ))}
          </Table>
        ) : <Empty title="Nobody remembered yet" body="After a call is summarised, the caller appears here." />}
      </section>
      <p className="mt-6 text-sm text-muted">Do-not-call list: <Link className="text-brand-700 hover:underline" href="/calling-agent/contacts">Contacts &amp; do-not-call</Link>. Notifications appear in the bell at the top of every page.</p>
    </div>
  );
}

"use client";

import { useParams } from "next/navigation";
import { useState } from "react";

import { Badge, ErrorBox, Field, Loading, Modal, PageHeader, Stat, Table } from "@/components/ui";
import { useApi } from "@/hooks/useApi";
import { api, fmtDate } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type { Campaign, CampaignProgress } from "@/types";

type Detail = Campaign & {
  stats: { contacts_by_status: Record<string, number>; outcomes: Record<string, number>; attempts: number; progress: CampaignProgress };
};
type CC = { id: string; contact_id: string; name: string | null; phone: string; status: string; ineligible_reason: string | null; attempts: number; last_outcome: string | null; next_attempt_at: string | null };

const PAUSE_REASONS: Record<string, string> = {
  manual: "Paused by a team member.",
  carrier_rejections: "Auto-paused: the carrier rejected several calls in a row. Check the caller ID number, then resume. Contact Kokila support if it continues.",
  minute_cap_reached: "Auto-paused: this campaign reached its talk-time cap. Raise the cap in Settings to continue.",
};

const BUCKETS: { key: keyof CampaignProgress["buckets"]; label: string; tone: string }[] = [
  { key: "interested", label: "Interested", tone: "bg-emerald-500" },
  { key: "call_back", label: "Call back", tone: "bg-brand-500" },
  { key: "not_interested", label: "Not interested", tone: "bg-zinc-400" },
  { key: "no_answer_retrying", label: "No answer / retrying", tone: "bg-amber-400" },
];

function eta(minutes: number) {
  if (!minutes) return "—";
  if (minutes < 60) return `${minutes} min`;
  const h = Math.floor(minutes / 60);
  return `${h} h ${minutes % 60} min`;
}

function LiveProgress({ c }: { c: Detail }) {
  const p = c.stats.progress;
  const pct = p.total ? Math.round((p.called / p.total) * 100) : 0;
  return (
    <div className="card mt-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-semibold">Live progress</h2>
        <span className="text-xs text-muted">
          {p.calls_last_minute} dial{p.calls_last_minute === 1 ? "" : "s"} in the last minute · avg call {p.avg_call_seconds}s · {p.minutes_used} min used
          {c.max_minutes ? ` of ${c.max_minutes}` : ""}
        </span>
      </div>
      <div className="mt-3 h-3 w-full overflow-hidden rounded-full bg-panel" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label="Contacts called">
        <div className="h-full rounded-full bg-brand-500 transition-all" style={{ width: `${pct}%` }} />
      </div>
      <div className="mt-4 grid gap-4 sm:grid-cols-4">
        <Stat label="Called" value={`${p.called} / ${p.total}`} hint={`${pct}% of the list`} />
        <Stat label="Remaining" value={p.remaining} hint={p.in_progress ? `${p.in_progress} on a call now` : undefined} />
        <Stat label="Calling time left" value={c.status === "running" ? eta(p.eta_minutes) : "—"} hint="estimate, inside calling hours" />
        <Stat label="Attempts" value={c.stats.attempts} />
      </div>
      <div className="mt-4 grid gap-3 sm:grid-cols-4">
        {BUCKETS.map((b) => (
          <div key={b.key} className="flex items-center gap-2 rounded-lg border border-line px-3 py-2 text-sm">
            <span className={`h-2.5 w-2.5 rounded-full ${b.tone}`} aria-hidden />
            <span className="flex-1">{b.label}</span>
            <span className="font-semibold">{p.buckets[b.key]}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

type SettingsForm = {
  name: string;
  window_start: string;
  window_end: string;
  max_concurrency: number;
  max_calls_per_minute: number;
  max_attempts: number;
  retry_delay_minutes: number;
  dedupe_days: number;
  max_minutes: string;
  auto_pause_after_failures: number;
};

function SettingsModal({ c, open, onClose, onSaved }: { c: Detail; open: boolean; onClose: () => void; onSaved: () => void }) {
  const [f, setF] = useState<SettingsForm>({
    name: c.name,
    window_start: c.window_start,
    window_end: c.window_end,
    max_concurrency: c.max_concurrency,
    max_calls_per_minute: c.max_calls_per_minute,
    max_attempts: c.max_attempts,
    retry_delay_minutes: c.retry_delay_minutes,
    dedupe_days: c.dedupe_days,
    max_minutes: c.max_minutes?.toString() ?? "",
    auto_pause_after_failures: c.auto_pause_after_failures,
  });
  const [error, setError] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);
  const num = (k: keyof SettingsForm) => (e: React.ChangeEvent<HTMLInputElement>) => setF({ ...f, [k]: e.target.value === "" ? "" : Number(e.target.value) });
  const save = async () => {
    setError(null);
    setSaving(true);
    try {
      await api(`/campaigns/${c.id}`, { method: "PATCH", body: { ...f, max_minutes: f.max_minutes === "" ? null : Number(f.max_minutes) } });
      onSaved();
      onClose();
    } catch (e) {
      setError(e);
    } finally {
      setSaving(false);
    }
  };
  return (
    <Modal open={open} title="Campaign settings" onClose={onClose}>
      <div className="space-y-3">
        <ErrorBox error={error} />
        {c.status === "running" && <p className="text-xs text-muted">Changes apply on the next dialling tick (within 15 seconds). Calls already in progress are not affected.</p>}
        <Field label="Name"><input className="input" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Calling from"><input className="input" value={f.window_start} onChange={(e) => setF({ ...f, window_start: e.target.value })} /></Field>
          <Field label="Calling until"><input className="input" value={f.window_end} onChange={(e) => setF({ ...f, window_end: e.target.value })} /></Field>
          <Field label="Parallel calls"><input className="input" type="number" min={1} max={100} value={f.max_concurrency} onChange={num("max_concurrency")} /></Field>
          <Field label="Max dials per minute"><input className="input" type="number" min={1} max={600} value={f.max_calls_per_minute} onChange={num("max_calls_per_minute")} /></Field>
          <Field label="Attempts per contact"><input className="input" type="number" min={1} max={5} value={f.max_attempts} onChange={num("max_attempts")} /></Field>
          <Field label="Retry after (min)"><input className="input" type="number" min={15} value={f.retry_delay_minutes} onChange={num("retry_delay_minutes")} /></Field>
          <Field label="Skip numbers reached in last (days)" hint="0 turns this off"><input className="input" type="number" min={0} max={365} value={f.dedupe_days} onChange={num("dedupe_days")} /></Field>
          <Field label="Talk-time cap (minutes)" hint="Empty = no cap"><input className="input" type="number" min={1} value={f.max_minutes} onChange={(e) => setF({ ...f, max_minutes: e.target.value })} /></Field>
          <Field label="Auto-pause after failures" hint="Consecutive carrier rejections; 0 = never"><input className="input" type="number" min={0} max={100} value={f.auto_pause_after_failures} onChange={num("auto_pause_after_failures")} /></Field>
        </div>
        <div className="flex justify-end gap-2 pt-2">
          <button className="btn-secondary" onClick={onClose}>Cancel</button>
          <button className="btn-primary" disabled={saving} onClick={save}>{saving ? "Saving…" : "Save changes"}</button>
        </div>
      </div>
    </Modal>
  );
}

export default function CampaignDetail() {
  const { id } = useParams<{ id: string }>();
  const { can } = useAuth();
  const q = useApi<Detail>(`/campaigns/${id}`, { refetchInterval: 5000 });
  const contacts = useApi<{ items: CC[] }>(`/campaigns/${id}/contacts?limit=200`, { refetchInterval: 10000 });
  const [tag, setTag] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  if (q.isLoading) return <Loading />;
  if (q.error) return <ErrorBox error={q.error} />;
  const c = q.data!;
  const act = async (path: string, body?: unknown) => {
    setError(null);
    setMsg(null);
    try {
      const r = await api<Record<string, unknown>>(path, { method: "POST", body });
      setMsg(Object.entries(r).filter(([, v]) => typeof v !== "object").map(([k, v]) => `${k}: ${v}`).join(" · "));
      q.refetch();
      contacts.refetch();
    } catch (e) {
      setError(e);
    }
  };
  const s = c.stats.contacts_by_status;
  const closed = ["completed", "cancelled"].includes(c.status);

  return (
    <div>
      <PageHeader
        title={c.name}
        subtitle={`${c.kind === "instant" ? "Instant-lead queue · " : ""}Purpose: ${c.purpose} · ${c.window_start}–${c.window_end} ${c.timezone} · ${c.max_concurrency} parallel · ${c.max_calls_per_minute}/min`}
        actions={can("campaigns:control") && <>
          <Badge>{c.status}</Badge>
          {can("campaigns:write") && !closed && <button className="btn-secondary" onClick={() => setEditing(true)}>Settings</button>}
          {["draft", "scheduled"].includes(c.status) && <button className="btn-primary" onClick={() => act(`/campaigns/${id}/start`)}>Start</button>}
          {c.status === "running" && <><button className="btn-secondary" onClick={() => act(`/campaigns/${id}/dispatch-now`)}>Dispatch now</button><button className="btn-secondary" onClick={() => act(`/campaigns/${id}/pause`)}>Pause</button></>}
          {c.status === "paused" && <button className="btn-primary" onClick={() => act(`/campaigns/${id}/resume`)}>Resume</button>}
          {!closed && c.kind !== "instant" && <button className="btn-danger" onClick={() => window.confirm("Cancel this campaign?") && act(`/campaigns/${id}/cancel`)}>Cancel</button>}
        </>} />
      <ErrorBox error={error} />
      {msg && <div className="mb-3 rounded-lg bg-panel px-4 py-2 text-sm">{msg}</div>}
      {c.status === "paused" && c.pause_reason && (
        <div className="mb-3 rounded-lg border border-amber-300 bg-amber-50 px-4 py-2 text-sm text-amber-900" role="status">
          {PAUSE_REASONS[c.pause_reason] ?? `Paused: ${c.pause_reason}`}
        </div>
      )}
      <LiveProgress c={c} />
      <div className="mt-4 grid gap-4 sm:grid-cols-3">
        <Stat label="Eligible" value={s.eligible ?? 0} />
        <Stat label="Not callable" value={s.ineligible ?? 0} hint="no consent / suppressed / reached recently" />
        <Stat label="Finished" value={(s.completed ?? 0) + (s.exhausted ?? 0)} />
      </div>
      {can("campaigns:write") && !closed && c.kind !== "instant" && (
        <div className="card mt-4 flex flex-wrap items-end gap-3">
          <Field label="Add all contacts with tag"><input className="input" value={tag} onChange={(e) => setTag(e.target.value)} placeholder="e.g. diwali-leads" /></Field>
          <button className="btn-secondary" disabled={!tag} onClick={() => act(`/campaigns/${id}/contacts`, { tag })}>Add contacts</button>
        </div>
      )}
      <h2 className="mb-3 mt-6 font-semibold">Contacts</h2>
      <Table head={["Contact", "Status", "Reason", "Attempts", "Last outcome", "Next attempt"]}>
        {contacts.data?.items.map((x) => (
          <tr key={x.id}>
            <td className="td">{x.name ?? "—"} <span className="font-mono text-xs text-muted">{x.phone}</span></td>
            <td className="td"><Badge>{x.status}</Badge></td>
            <td className="td text-xs">{x.ineligible_reason ?? ""}</td>
            <td className="td">{x.attempts}</td>
            <td className="td">{x.last_outcome ? <Badge>{x.last_outcome}</Badge> : "—"}</td>
            <td className="td">{fmtDate(x.next_attempt_at)}</td>
          </tr>
        ))}
      </Table>
      {editing && <SettingsModal c={c} open={editing} onClose={() => setEditing(false)} onSaved={() => q.refetch()} />}
    </div>
  );
}

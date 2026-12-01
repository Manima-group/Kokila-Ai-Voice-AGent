"use client";

import Link from "next/link";
import { useState } from "react";

import { Badge, Empty, ErrorBox, Loading, PageHeader, Table } from "@/components/ui";
import { useApi, useMutate } from "@/hooks/useApi";
import { download, fmtDate } from "@/lib/api";
import { useAuth } from "@/lib/auth";

type Row = {
  id: string;
  contact_id: string;
  name: string | null;
  phone: string;
  status: string;
  score: number;
  hot: boolean;
  source: string;
  last_outcome: string | null;
  next_follow_up_at: string | null;
  qualification: Record<string, unknown>;
  updated_at: string;
};
type Res = { summary: { total: number; qualified: number; pending_callback: number; hot: number; by_status: Record<string, number> }; items: Row[]; total: number };

const STAGES = ["new", "contacted", "qualified", "converted", "unqualified", "lost"];
const OUTCOMES = ["interested", "qualified", "callback_requested", "appointment_requested", "appointment_confirmed", "not_interested", "no_answer", "human_transfer", "do_not_call"];
const SOURCES: Record<string, string> = { instant_lead: "Instant leads", campaign: "Campaigns", inbound_call: "Incoming calls", manual: "Added manually", import: "Imported" };
type View = "pipeline" | "list" | "cards" | "priority";

function Captured({ q }: { q: Record<string, unknown> }) {
  const entries = Object.entries(q).filter(([, v]) => v !== "" && v != null).slice(0, 4);
  if (!entries.length) return null;
  return (
    <div className="mt-1 flex flex-wrap gap-1">
      {entries.map(([k, v]) => <span key={k} className="rounded bg-panel px-1.5 py-0.5 text-[11px] text-muted">{k.replaceAll("_", " ")}: <b className="text-ink">{String(v).slice(0, 40)}</b></span>)}
    </div>
  );
}

function LeadCard({ l }: { l: Row }) {
  return (
    <Link href={`/calling-agent/contacts/${l.contact_id}`} className="block rounded-lg border border-line bg-white p-3 text-sm hover:border-brand-300">
      <div className="flex items-center justify-between gap-2">
        <span className="truncate font-medium">{l.name ?? l.phone}</span>
        {l.hot && <span className="text-xs" title="Hot lead" aria-label="Hot lead">🔥</span>}
      </div>
      <div className="font-mono text-xs text-muted">{l.phone}</div>
      <div className="mt-1 flex flex-wrap items-center gap-1">{l.last_outcome && <Badge>{l.last_outcome.replaceAll("_", " ")}</Badge>}<span className="text-xs text-muted">score {l.score}</span></div>
      <Captured q={l.qualification} />
    </Link>
  );
}

export default function Leads() {
  const { can } = useAuth();
  const [view, setView] = useState<View>("pipeline");
  const [q, setQ] = useState("");
  const [sort, setSort] = useState("recent");
  const [source, setSource] = useState("");
  const [outcome, setOutcome] = useState("");
  const [days, setDays] = useState("");
  const [hot, setHot] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const update = useMutate<{ id: string; status: string }>("PATCH", (b) => `/leads/${b.id}`, ["/insights/leads"], (b) => ({ status: b.status }));
  const filters = new URLSearchParams({
    ...(q && { q }),
    ...(source && { source }),
    ...(outcome && { outcome }),
    ...(days && { contacted_days: days }),
    ...(hot && { hot_only: "true" }),
  });
  const res = useApi<Res>(`/insights/leads?${filters}&sort=${view === "priority" ? "follow_up" : sort}&limit=500`, { refetchInterval: 20000 });
  const s = res.data?.summary;
  const counters: [string, number | undefined, string][] = [
    ["Total leads", s?.total, "text-ink"],
    ["Qualified", s?.qualified, "text-emerald-600"],
    ["Pending call-back", s?.pending_callback, "text-brand-600"],
    ["Hot leads", s?.hot, "text-red-600"],
  ];
  const exportCsv = async () => {
    setError(null);
    try {
      await download(`/insights/leads.csv?${filters}`, "kokila-leads.csv");
    } catch (e) {
      setError(e);
    }
  };
  return (
    <div>
      <PageHeader title="Leads & results" subtitle="Everyone your AI employees have spoken with, with the details they captured."
        actions={<><button className="btn-secondary" onClick={() => res.refetch()} aria-label="Refresh">↻</button>{can("leads:read") && <button className="btn-secondary" onClick={exportCsv}>Export CSV</button>}</>} />
      <ErrorBox error={error || res.error} />
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {counters.map(([label, v, tone]) => (
          <div key={label} className="card flex items-center justify-between py-3"><span className="text-sm text-muted">{label}</span><span className={`text-2xl font-bold ${tone}`}>{v ?? "—"}</span></div>
        ))}
      </div>
      <div className="mt-4 flex flex-wrap items-center gap-2 text-sm">
        <input className="input w-64" placeholder="Search name, phone or captured info…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search leads" />
        <select className="input w-40" value={sort} onChange={(e) => setSort(e.target.value)} aria-label="Sort"><option value="recent">Most recent</option><option value="score">Highest score</option><option value="follow_up">Next follow-up</option></select>
        <div className="ml-auto flex rounded-lg border border-line bg-white p-0.5" role="tablist" aria-label="View">
          {(["pipeline", "list", "cards", "priority"] as View[]).map((v) => (
            <button key={v} role="tab" aria-selected={view === v} className={`rounded-md px-3 py-1.5 capitalize ${view === v ? "bg-ink font-medium text-white" : "text-muted"}`} onClick={() => setView(v)}>{v}</button>
          ))}
        </div>
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-2 text-sm">
        <select className="input w-44" value={source} onChange={(e) => setSource(e.target.value)} aria-label="Channel"><option value="">All channels</option>{Object.entries(SOURCES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>
        <select className="input w-44" value={days} onChange={(e) => setDays(e.target.value)} aria-label="Last contacted"><option value="">Last contacted: any</option><option value="1">Today</option><option value="7">Last 7 days</option><option value="30">Last 30 days</option></select>
        <select className="input w-48" value={outcome} onChange={(e) => setOutcome(e.target.value)} aria-label="Outcome"><option value="">All outcomes</option>{OUTCOMES.map((o) => <option key={o} value={o}>{o.replaceAll("_", " ")}</option>)}</select>
        <button className={`btn-secondary ${hot ? "border-red-300 bg-red-50 text-red-700" : ""}`} aria-pressed={hot} onClick={() => setHot(!hot)}>🔥 Hot only</button>
      </div>
      <p className="mt-3 text-sm text-muted">Showing <b>{res.data?.items.length ?? 0}</b> of {res.data?.total ?? 0} leads</p>
      {res.isLoading ? <Loading /> : !res.data?.items.length ? (
        <Empty title="No leads yet" body="Everyone your employees call or answer lands here, with the outcome, the details they captured, and a full transcript." action={<Link className="btn-primary" href="/calling-agent/agents">Go to my employees</Link>} />
      ) : view === "pipeline" ? (
        <div className="mt-2 flex gap-3 overflow-x-auto pb-2">
          {STAGES.map((st) => {
            const col = res.data!.items.filter((l) => l.status === st);
            return (
              <section key={st} className="w-64 shrink-0 rounded-xl bg-panel p-2" aria-label={st}>
                <div className="mb-2 flex items-center justify-between px-1 text-sm font-medium capitalize">{st} <span className="text-xs text-muted">{col.length}</span></div>
                <div className="space-y-2">{col.map((l) => <LeadCard key={l.id} l={l} />)}</div>
              </section>
            );
          })}
        </div>
      ) : view === "cards" ? (
        <div className="mt-2 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">{res.data.items.map((l) => <LeadCard key={l.id} l={l} />)}</div>
      ) : (
        <Table head={view === "priority" ? ["Follow up", "Lead", "Outcome", "Score", "Captured"] : ["Lead", "Status", "Outcome", "Score", "Channel", "Updated"]}>
          {res.data.items.map((l) => view === "priority" ? (
            <tr key={l.id} className="hover:bg-panel">
              <td className="td">{l.next_follow_up_at ? fmtDate(l.next_follow_up_at) : <span className="text-muted">—</span>}</td>
              <td className="td"><Link className="font-medium text-brand-700 hover:underline" href={`/calling-agent/contacts/${l.contact_id}`}>{l.name ?? l.phone}</Link> {l.hot && "🔥"}</td>
              <td className="td">{l.last_outcome ? <Badge>{l.last_outcome.replaceAll("_", " ")}</Badge> : "—"}</td>
              <td className="td">{l.score}</td>
              <td className="td"><Captured q={l.qualification} /></td>
            </tr>
          ) : (
            <tr key={l.id} className="hover:bg-panel">
              <td className="td"><Link className="font-medium text-brand-700 hover:underline" href={`/calling-agent/contacts/${l.contact_id}`}>{l.name ?? "—"}</Link> <span className="font-mono text-xs text-muted">{l.phone}</span> {l.hot && "🔥"}<Captured q={l.qualification} /></td>
              <td className="td">
                {can("leads:write") ? (
                  <select className="input w-36" value={l.status} onChange={(e) => update.mutate({ id: l.id, status: e.target.value })} aria-label="Lead status">
                    {STAGES.map((st) => <option key={st}>{st}</option>)}
                  </select>
                ) : <Badge>{l.status}</Badge>}
              </td>
              <td className="td">{l.last_outcome ? <Badge>{l.last_outcome.replaceAll("_", " ")}</Badge> : "—"}</td>
              <td className="td">{l.score}</td>
              <td className="td text-xs">{SOURCES[l.source] ?? l.source}</td>
              <td className="td">{fmtDate(l.updated_at)}</td>
            </tr>
          ))}
        </Table>
      )}
    </div>
  );
}

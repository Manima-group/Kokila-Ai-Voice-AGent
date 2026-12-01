"use client";

import { useState } from "react";

import { Columns, Funnel, HBars } from "@/components/charts";
import { ErrorBox, Loading, PageHeader, Stat } from "@/components/ui";
import { useApi } from "@/hooks/useApi";
import { fmtINR } from "@/lib/api";
import type { Agent } from "@/types";

type Perf = {
  calls: number;
  connected: number;
  connect_rate: number | null;
  conversion: number | null;
  avg_call_seconds: number | null;
  leads: number;
  success_rate: number | null;
  credits_used_minor: number;
  series: { day: string; calls: number; connected: number; positive: number }[];
  funnel: { stage: string; count: number }[];
  outcomes: Record<string, number>;
  by_channel: { channel: string; calls: number; connected: number; positive: number }[];
  busiest_hours: { hour: number; calls: number; connected: number }[];
};
const pct = (v: number | null) => (v == null ? "—" : `${Math.round(v * 100)}%`);
const RANGES: [string, number][] = [["Last 7 days", 7], ["Last 30 days", 30], ["Last 90 days", 90]];
const CHANNEL_LABEL: Record<string, string> = { inbound: "Incoming", instant: "Instant leads", bulk: "Campaigns", direct: "Tests & API" };

export default function Performance() {
  const [days, setDays] = useState(30);
  const [custom, setCustom] = useState<{ start: string; end: string } | null>(null);
  const [agent, setAgent] = useState("");
  const [channel, setChannel] = useState("");
  const [issues, setIssues] = useState(false);
  const [minDur, setMinDur] = useState(0);
  const [includeTests, setIncludeTests] = useState(false);
  const agents = useApi<Agent[]>("/agents");
  const qs = new URLSearchParams({
    ...(custom?.start && custom?.end ? { start: custom.start, end: custom.end } : { days: String(days) }),
    ...(agent && { agent_id: agent }),
    ...(channel && { channel }),
    ...(issues && { issues_only: "true" }),
    ...(minDur > 0 && { min_duration: String(minDur) }),
    ...(includeTests && { include_mock: "true" }),
  });
  const q = useApi<Perf>(`/insights/performance?${qs}`);
  const p = q.data;
  return (
    <div>
      <PageHeader title="Performance" subtitle="How your AI employees are doing. Days and hours are India time." actions={<button className="btn-secondary" onClick={() => q.refetch()} aria-label="Refresh">↻</button>} />
      <div className="mb-4 flex flex-wrap items-center gap-2 text-sm">
        <div className="flex rounded-lg border border-line bg-white p-0.5" role="group" aria-label="Date range">
          {RANGES.map(([label, d]) => (
            <button key={d} className={`rounded-md px-3 py-1.5 ${!custom && days === d ? "bg-brand-50 font-medium text-brand-700" : "text-muted"}`} onClick={() => { setDays(d); setCustom(null); }}>{label}</button>
          ))}
          <button className={`rounded-md px-3 py-1.5 ${custom ? "bg-brand-50 font-medium text-brand-700" : "text-muted"}`} onClick={() => setCustom({ start: "", end: "" })}>Custom</button>
        </div>
        {custom && (
          <>
            <input type="date" className="input w-40" value={custom.start} onChange={(e) => setCustom({ ...custom, start: e.target.value })} aria-label="From" />
            <input type="date" className="input w-40" value={custom.end} onChange={(e) => setCustom({ ...custom, end: e.target.value })} aria-label="To" />
          </>
        )}
        <select className="input w-48" value={agent} onChange={(e) => setAgent(e.target.value)} aria-label="Employee">
          <option value="">All employees</option>{agents.data?.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
        </select>
        <select className="input w-44" value={channel} onChange={(e) => setChannel(e.target.value)} aria-label="Channel">
          <option value="">All channels</option>{Object.entries(CHANNEL_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <label className="flex items-center gap-1.5"><input type="checkbox" checked={issues} onChange={(e) => setIssues(e.target.checked)} /> Issues only</label>
        <label className="flex items-center gap-1.5">Min duration <input type="number" min={0} className="input w-20" value={minDur} onChange={(e) => setMinDur(Number(e.target.value) || 0)} /> s</label>
        <label className="flex items-center gap-1.5"><input type="checkbox" checked={includeTests} onChange={(e) => setIncludeTests(e.target.checked)} /> Include test calls</label>
      </div>
      {q.isLoading ? <Loading /> : q.error ? <ErrorBox error={q.error} /> : p && (
        <>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Stat label="Calls" value={p.calls} />
            <Stat label="Connect rate" value={pct(p.connect_rate)} hint={`${p.connected} reached a person`} />
            <Stat label="Conversion" value={pct(p.conversion)} hint="interested or booked, of connected" />
            <Stat label="Avg call length" value={p.avg_call_seconds ? `${p.avg_call_seconds}s` : "—"} />
          </div>
          <div className="mt-4 grid gap-4 sm:grid-cols-3">
            <Stat label="Leads" value={p.leads} hint="people who were interested or booked" />
            <Stat label="Success rate" value={pct(p.success_rate)} hint="clean calls (no technical failure)" />
            <Stat label="Credits used" value={p.credits_used_minor ? fmtINR(p.credits_used_minor) : "—"} hint="prepaid talk time only" />
          </div>
          <div className="mt-4 grid gap-4 lg:grid-cols-3">
            <section className="card lg:col-span-2"><h2 className="mb-1 font-semibold">Calls over time</h2><p className="mb-3 text-xs text-muted">India days · dark = connected</p>
              <Columns label="Calls per day" data={p.series.map((s) => ({ key: s.day.slice(5), value: s.calls, secondary: s.connected, hint: s.day }))} />
            </section>
            <section className="card"><h2 className="mb-3 font-semibold">Conversion funnel</h2><Funnel stages={p.funnel} /></section>
            <section className="card"><h2 className="mb-3 font-semibold">Outcomes</h2>
              <HBars label="Outcomes" data={Object.entries(p.outcomes).sort((a, b) => b[1] - a[1]).map(([k, v]) => ({ key: k, value: v }))} />
            </section>
            <section className="card"><h2 className="mb-3 font-semibold">By channel</h2>
              <HBars label="Calls by channel" data={p.by_channel.map((c) => ({ key: CHANNEL_LABEL[c.channel] ?? c.channel, value: c.calls, note: c.calls ? `${Math.round((c.connected / c.calls) * 100)}% connected` : undefined }))} />
            </section>
            <section className="card"><h2 className="mb-1 font-semibold">Busiest hours</h2><p className="mb-3 text-xs text-muted">India time · each bar is one hour</p>
              <Columns label="Calls by hour" height={120} data={p.busiest_hours.map((h) => ({ key: `${h.hour}:00`, value: h.calls, secondary: h.connected }))} />
            </section>
          </div>
        </>
      )}
    </div>
  );
}

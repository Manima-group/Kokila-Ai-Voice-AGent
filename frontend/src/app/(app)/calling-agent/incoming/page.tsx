"use client";

import Link from "next/link";
import { useState } from "react";

import { Badge, Empty, ErrorBox, Loading, PageHeader, Table } from "@/components/ui";
import { useApi, useMutate } from "@/hooks/useApi";
import { fmtDate } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type { Agent, Call, Page } from "@/types";

type Overview = {
  answering: boolean;
  answered_today: number;
  checklist: { key: string; title: string; done: boolean }[];
  numbers: { id: string; e164: string; label: string | null; agent_id: string | null; agent_name: string | null; live: boolean; rental_status: string }[];
  receptionists: { id: string; name: string }[];
};
type Missed = { items: { phone: string; missed_calls: number; last_missed_at: string; contact_id: string | null; called_back: boolean }[] };

const ACTIONS: Record<string, { label: string; href: string }> = {
  number: { label: "Get a number", href: "/calling-agent/phone-numbers" },
  receptionist: { label: "Hire a receptionist", href: "/calling-agent" },
  attach: { label: "Attach to number", href: "#numbers" },
};

export default function Incoming() {
  const { can } = useAuth();
  const [tab, setTab] = useState<"overview" | "calls" | "missed">("overview");
  const ov = useApi<Overview>("/workspace/inbound", { refetchInterval: 20000 });
  const agents = useApi<Agent[]>("/agents");
  const calls = useApi<Page<Call>>(tab === "calls" ? "/calls?direction=inbound&limit=50" : null);
  const missed = useApi<Missed>(tab === "missed" ? "/workspace/inbound/missed?days=7" : null);
  const patch = useMutate<{ id: string; agent: string | null }>("PATCH", (b) => `/phone-numbers/${b.id}`, ["/workspace/inbound", "/phone-numbers"], (b) => ({ inbound_agent_id: b.agent }));
  if (ov.isLoading) return <Loading />;
  if (ov.error || !ov.data) return <ErrorBox error={ov.error} />;
  const d = ov.data;
  const done = d.checklist.filter((c) => c.done).length;
  const published = agents.data?.filter((a) => a.status === "published") ?? [];
  return (
    <div>
      <PageHeader title="Incoming calls" subtitle="Calls to your number, answered."
        actions={<button className="btn-secondary" onClick={() => ov.refetch()} aria-label="Refresh">↻</button>} />
      <div className="-mt-2 mb-4 flex items-center gap-2 text-sm">
        <Badge tone={d.answering ? "green" : "red"}>{d.answering ? "Answering" : "Not answering"}</Badge>
        <span className="text-muted">· {d.answered_today} answered today</span>
      </div>
      <ErrorBox error={patch.error} />
      {done < d.checklist.length && (
        <section className="card mb-4" aria-label="Setup">
          <div className="mb-2 flex justify-between text-sm"><b>Not answering yet</b><span className="text-muted">{done}/{d.checklist.length} done</span></div>
          <ul className="divide-y divide-line">
            {d.checklist.map((c) => (
              <li key={c.key} className="flex items-center justify-between py-2 text-sm">
                <span className="flex items-center gap-2"><span className={`flex h-5 w-5 items-center justify-center rounded-full border text-xs ${c.done ? "border-emerald-500 bg-emerald-500 text-white" : "border-line"}`}>{c.done ? "✓" : ""}</span>{c.title}</span>
                {!c.done && <Link className="btn-secondary text-xs" href={ACTIONS[c.key].href}>{ACTIONS[c.key].label}</Link>}
              </li>
            ))}
          </ul>
        </section>
      )}
      <div className="mb-4 flex gap-4 border-b border-line text-sm" role="tablist">
        {([["overview", "Overview"], ["calls", "Calls"], ["missed", "Missed callers"]] as const).map(([k, l]) => (
          <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)} className={`-mb-px border-b-2 px-1 pb-2 ${tab === k ? "border-brand-600 font-medium text-brand-700" : "border-transparent text-muted"}`}>{l}</button>
        ))}
      </div>
      {tab === "overview" && (
        <div className="grid gap-4 lg:grid-cols-3">
          <section id="numbers" className="card lg:col-span-2">
            <div className="mb-3 flex items-center justify-between"><h2 className="font-semibold">Which number rings whom</h2><span className="text-xs text-muted">{d.numbers.filter((n) => n.live).length}/{d.numbers.length} live</span></div>
            {d.numbers.length ? (
              <Table head={["Number", "Answered by", "Status"]}>
                {d.numbers.map((n) => (
                  <tr key={n.id}>
                    <td className="td font-mono text-xs">{n.e164} {n.label && <span className="font-sans text-muted">({n.label})</span>}</td>
                    <td className="td">
                      {can("phone_numbers:write") ? (
                        <select className="input w-56" value={n.agent_id ?? ""} onChange={(e) => patch.mutate({ id: n.id, agent: e.target.value || null })} aria-label={`Agent for ${n.e164}`}>
                          <option value="">Nobody (call-backs only)</option>
                          {published.map((a) => <option key={a.id} value={a.id}>{a.name}{a.channel === "inbound" ? "" : ` · ${a.channel}`}</option>)}
                        </select>
                      ) : n.agent_name ?? "—"}
                    </td>
                    <td className="td">{n.rental_status === "overdue" ? <Badge tone="red">Rental overdue</Badge> : <Badge tone={n.live ? "green" : "grey"}>{n.live ? "Live" : "Not answering"}</Badge>}</td>
                  </tr>
                ))}
              </Table>
            ) : <Empty title="No numbers yet" body="Get a number to receive calls." action={<Link className="btn-primary" href="/calling-agent/phone-numbers">Get a number</Link>} />}
            <p className="mt-3 text-xs text-muted">Even without a receptionist, when a lead your employee called rings that number back, the same employee answers and continues the conversation (Calling settings → Smart follow-ups).</p>
          </section>
          <aside className="card text-sm">
            <h3 className="font-semibold">Hear it yourself</h3>
            <p className="mt-1 text-muted">Ring your number, or run a test call in the browser.</p>
            <Link className="btn-secondary mt-3" href="/calling-agent/voice-test">Test call</Link>
          </aside>
        </div>
      )}
      {tab === "calls" && (calls.data?.items.length ? (
        <Table head={["When", "From", "Status", "Outcome", "Duration"]}>
          {calls.data.items.map((c) => (
            <tr key={c.id} className="hover:bg-panel">
              <td className="td"><Link className="text-brand-700 hover:underline" href={`/calling-agent/calls/${c.id}`}>{fmtDate(c.created_at)}</Link> {c.is_mock && <Badge tone="orange">test</Badge>}</td>
              <td className="td font-mono text-xs">{c.from_number ?? "—"}</td>
              <td className="td"><Badge>{c.status}</Badge></td>
              <td className="td">{c.outcome ? <Badge>{c.outcome}</Badge> : "—"}</td>
              <td className="td">{c.duration_seconds}s</td>
            </tr>
          ))}
        </Table>
      ) : <Empty title="No incoming calls yet" />)}
      {tab === "missed" && (missed.data?.items.length ? (
        <Table head={["Caller", "Missed calls", "Last missed", "Called back?"]}>
          {missed.data.items.map((m) => (
            <tr key={m.phone}>
              <td className="td font-mono text-xs">{m.contact_id ? <Link className="text-brand-700 hover:underline" href={`/calling-agent/contacts/${m.contact_id}`}>{m.phone}</Link> : m.phone}</td>
              <td className="td">{m.missed_calls}</td>
              <td className="td">{fmtDate(m.last_missed_at)}</td>
              <td className="td">{m.called_back ? <Badge tone="green">Yes</Badge> : <Badge tone="orange">Not yet</Badge>}</td>
            </tr>
          ))}
        </Table>
      ) : <Empty title="No missed callers in the last 7 days" />)}
    </div>
  );
}

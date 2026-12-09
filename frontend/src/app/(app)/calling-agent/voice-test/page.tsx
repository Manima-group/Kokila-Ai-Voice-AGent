"use client";

import Link from "next/link";
import { useState } from "react";

import { ErrorBox, Field, MockNotice, PageHeader } from "@/components/ui";
import { useApi } from "@/hooks/useApi";
import { api } from "@/lib/api";
import { goLiveMessage, isPublicDemo, useDemoInfo } from "@/lib/demo";
import { callableNumbers, numberForAgent } from "@/lib/numbers";
import type { Agent, PhoneNumber } from "@/types";

type Allowance = { demo_public: boolean; seconds_left?: number; person_seconds?: number; call_seconds?: number; pool_minor?: number; pool_empty?: boolean };

const OUTCOMES = ["interested", "qualified", "not_interested", "callback_requested", "appointment_requested", "human_transfer", "do_not_call"];

export default function VoiceTest() {
  const demoInfo = useDemoInfo();
  const publicDemo = isPublicDemo(demoInfo);
  const allowance = useApi<Allowance>(publicDemo ? "/calls/test/allowance" : null);
  const agents = useApi<Agent[]>("/agents");
  const published = agents.data?.filter((a) => a.status === "published") ?? [];
  const numbers = useApi<PhoneNumber[]>("/phone-numbers");
  const [agentId, setAgentId] = useState("");
  const [modeChoice, setMode] = useState<"simulate" | "phone">("simulate");
  const mode = publicDemo ? "phone" : modeChoice; // the public demo only offers the real test call
  const [lines, setLines] = useState("Hello, I want to know about 2BHK flats in Whitefield.\nMy budget is around 80 lakhs.");
  const [outcome, setOutcome] = useState("interested");
  const [language, setLanguage] = useState("en");
  const [to, setTo] = useState("");
  const [fromChoice, setFromChoice] = useState<string | null>(null); // null = use the agent's own number
  const [result, setResult] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const activeAgent = agentId || published[0]?.id || "";
  // Picking an agent picks the number assigned to it (the user can still choose another).
  const from = fromChoice ?? numberForAgent(numbers.data, activeAgent)?.e164 ?? "";

  const go = async () => {
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const r = mode === "simulate"
        ? await api<Record<string, unknown>>("/calls/simulate", { method: "POST", body: { agent_id: agentId || published[0]?.id, utterances: lines.split("\n").filter(Boolean), outcome, language } })
        : await api<Record<string, unknown>>("/calls/test", { method: "POST", body: { agent_id: agentId || published[0]?.id, to_number: to, from_number: from } });
      setResult(r);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
      if (publicDemo) allowance.refetch();
    }
  };
  const a = allowance.data;
  const demoBlocked = publicDemo && !!a && (a.pool_empty || (a.seconds_left ?? 0) <= 0);

  return (
    <div className="max-w-3xl">
      <PageHeader title="Voice testing" subtitle="Exercise a published agent end-to-end through the real event pipeline." />
      {publicDemo ? (
        <div className={`mb-4 rounded-lg border px-4 py-3 text-sm ${demoBlocked ? "border-red-200 bg-red-50 text-red-800" : "border-brand-200 bg-brand-50 text-brand-800"}`} role="status">
          {!a ? "Checking your demo time…" : a.pool_empty ? (
            <><span className="font-semibold">The demo credits are used up,</span> so new test calls are paused. {goLiveMessage(demoInfo)}</>
          ) : (a.seconds_left ?? 0) <= 0 ? (
            <><span className="font-semibold">Your demo is complete.</span> You have used your free test call. {goLiveMessage(demoInfo)}</>
          ) : (
            <><span className="font-semibold">Your demo time left: {a.seconds_left} seconds.</span> Enter your own Indian mobile number and Kokila will call you for up to {a.call_seconds ?? 60} seconds. One free test call per person.</>
          )}
        </div>
      ) : (
        <div className="mb-4 flex gap-2" role="tablist">
          <button role="tab" aria-selected={mode === "simulate"} className={mode === "simulate" ? "btn-primary" : "btn-secondary"} onClick={() => setMode("simulate")}>Simulated conversation</button>
          <button role="tab" aria-selected={mode === "phone"} className={mode === "phone" ? "btn-primary" : "btn-secondary"} onClick={() => setMode("phone")}>Real test call</button>
        </div>
      )}
      <div className="card space-y-4">
        {mode === "simulate" ? <MockNotice /> : publicDemo ? null : (
          <p className="rounded-lg bg-panel px-4 py-2 text-xs text-muted">Kokila calls your own number with this agent. Needs a published agent and an active plan or credits. The call appears in Conversations a few seconds after it ends.</p>
        )}
        <Field label="Agent">
          <select className="input" value={agentId} onChange={(e) => { setAgentId(e.target.value); setFromChoice(null); }}>
            {published.length === 0 && <option value="">No published agents</option>}
            {published.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
          </select>
        </Field>
        {mode === "simulate" ? (
          <>
            <Field label="Caller utterances (one per line)"><textarea className="input" rows={4} value={lines} onChange={(e) => setLines(e.target.value)} /></Field>
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Simulated outcome"><select className="input" value={outcome} onChange={(e) => setOutcome(e.target.value)}>{OUTCOMES.map((o) => <option key={o}>{o}</option>)}</select></Field>
              <Field label="Language label"><select className="input" value={language} onChange={(e) => setLanguage(e.target.value)}>{["en", "hi", "kn", "te"].map((l) => <option key={l}>{l}</option>)}</select></Field>
            </div>
          </>
        ) : (
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Your phone number"><input className="input" value={to} onChange={(e) => setTo(e.target.value)} placeholder="+91…" /></Field>
            <Field label="From (your Kokila number)" hint="Filled in from the number assigned to this agent.">
              <select className="input" value={from} onChange={(e) => setFromChoice(e.target.value)}>
                <option value="">{callableNumbers(numbers.data).length ? "Select…" : "No numbers yet"}</option>
                {callableNumbers(numbers.data).map((n) => <option key={n.id} value={n.e164}>{n.e164}{n.label ? ` (${n.label})` : ""}{n.inbound_agent_id === activeAgent ? " · this agent" : ""}</option>)}
              </select>
            </Field>
          </div>
        )}
        <ErrorBox error={error} />
        <button className="btn-primary" disabled={busy || published.length === 0 || demoBlocked} onClick={go}>{busy ? "Running…" : mode === "simulate" ? "Run simulation" : "Place test call"}</button>
        {result && (
          <div className="rounded-lg border border-line bg-panel p-4 text-sm">
            {typeof result.call_id === "string" ? <>Simulation stored. <Link className="text-brand-700 underline" href={`/calling-agent/calls/${result.call_id}`}>Open call detail</Link></> : <>Calling now. Your phone should ring in a few seconds.{publicDemo ? ` The call ends after ${a?.call_seconds ?? 60} seconds.` : ""}</>}
          </div>
        )}
      </div>
    </div>
  );
}

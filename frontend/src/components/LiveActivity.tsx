"use client";

import Link from "next/link";
import { useState } from "react";

import { useApi } from "@/hooks/useApi";
import { fmtINR } from "@/lib/api";

type Live = {
  on_calls_now: number;
  talking: number;
  ringing: number;
  calls_per_min: number;
  first_calls_per_min: number;
  retries_per_min: number;
  waiting_for_result: number;
  updated_at: string;
};

export function LivePill() {
  const q = useApi<Live>("/insights/live", { refetchInterval: 10000 });
  const [open, setOpen] = useState(false);
  const d = q.data;
  if (!d) return null;
  const rows: [string, string | number][] = [
    ["On calls now", d.on_calls_now],
    ["Talking", d.talking],
    ["Ringing or connecting", d.ringing],
    ["Calls per minute", d.calls_per_min.toFixed(1)],
    ["First calls per minute", d.first_calls_per_min.toFixed(1)],
    ["Retries per minute", d.retries_per_min.toFixed(1)],
    ["Waiting for a result", d.waiting_for_result],
    ["Updated", new Date(d.updated_at).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", second: "2-digit" })],
  ];
  return (
    <div className="relative">
      <button className="btn-secondary flex items-center gap-2 whitespace-nowrap px-3 text-xs" onClick={() => setOpen(!open)} aria-expanded={open} aria-label={`${d.on_calls_now} on calls`}>
        <span className={`h-2 w-2 rounded-full ${d.on_calls_now ? "animate-pulse bg-emerald-500" : "bg-zinc-300"}`} aria-hidden />
        {d.on_calls_now} on calls <span className="text-muted">· {d.calls_per_min.toFixed(1)}/min</span>
      </button>
      {open && (
        <div className="absolute right-0 z-50 mt-2 w-80 rounded-xl border border-line bg-white p-4 shadow-xl" role="dialog" aria-label="Calling activity">
          <div className="mb-3 font-semibold">Calling activity</div>
          <dl className="space-y-1.5 text-sm">
            {rows.map(([k, v]) => (
              <div key={k} className="flex justify-between"><dt className="text-muted">{k}</dt><dd className="font-medium">{v}</dd></div>
            ))}
          </dl>
          <p className="mt-3 text-xs text-muted">Rates count calls started in the last five minutes. Calls waiting for a result have ended and are being summarised.</p>
          <Link href="/calling-agent/campaigns" className="mt-3 inline-block text-sm font-medium text-brand-700 hover:underline" onClick={() => setOpen(false)}>View campaigns →</Link>
        </div>
      )}
    </div>
  );
}

type Credits = { billing_mode: string; balance_minor: number; low_balance: boolean; minutes_left: { premium: number; standard: number } };

export function CreditsCard() {
  const q = useApi<Credits>("/billing/credits", { refetchInterval: 60000 });
  if (!q.data || q.data.billing_mode !== "prepaid") return null;
  const c = q.data;
  return (
    <div className="mt-6 rounded-xl border border-line p-3">
      <div className="text-[11px] font-semibold uppercase tracking-wider text-muted">Credits</div>
      <div className="mt-1 text-2xl font-bold">{(c.balance_minor / 100).toLocaleString("en-IN", { maximumFractionDigits: 2 })}</div>
      <div className="text-xs text-muted">{Math.floor(c.minutes_left.premium)}–{Math.floor(c.minutes_left.standard)} min of calls{c.low_balance ? " · low balance" : ""}</div>
      <Link href="/billing#credits" className="btn-secondary mt-2 block w-full text-center text-xs">+ Add credits</Link>
      <span className="sr-only">{fmtINR(c.balance_minor)}</span>
    </div>
  );
}

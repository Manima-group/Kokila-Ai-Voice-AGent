"use client";

import { useState } from "react";

import { Badge, Empty, ErrorBox, Loading, PageHeader, Stat, Table } from "@/components/ui";
import { useApi } from "@/hooks/useApi";
import { api, download, fmtDate, fmtINR } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { demoMessage, goLiveMessage, isPublicDemo, useDemoInfo } from "@/lib/demo";
import type { Page } from "@/types";

type Plan = { id: string; code: string; name: string; price_minor: number; included_minutes: number; max_agents: number; max_concurrent_calls: number; max_users: number; features: Record<string, boolean>; overage_per_minute_minor: number | null };
type Sub = { status: string; plan: Plan; minutes_used: number; minutes_included: number; current_period_end: string; billing_configured: boolean };
type Payment = { id: string; razorpay_order_id: string; amount_minor: number; status: string; created_at: string };
type Invoice = { id: string; number: string; total_minor: number; tax_minor: number; status: string; period_start: string; period_end: string; created_at: string };

type RazorpayInstance = { open: () => void; on: (event: "payment.failed", cb: (resp: { error?: { description?: string; reason?: string } }) => void) => void };

declare global {
  interface Window {
    Razorpay?: new (opts: Record<string, unknown>) => RazorpayInstance;
  }
}

type Order = { order_id: string; amount_minor: number; currency: string; key_id: string };
type Verified = { status: string; message: string };

/** Open Razorpay Standard Checkout for an order created by our API, then verify the signature server-side. */
async function openCheckout(
  order: Order,
  description: string,
  done: { onVerified: (r: Verified) => void; onCancel: () => void; onError: (e: unknown) => void },
): Promise<void> {
  await loadCheckout();
  const rzp = new window.Razorpay!({
    key: order.key_id, amount: order.amount_minor, currency: order.currency, order_id: order.order_id, name: "Kokila", description,
    theme: { color: "#ea580c" },
    modal: { ondismiss: done.onCancel },
    handler: async (resp: Record<string, string>) => {
      try {
        done.onVerified(await api<Verified>("/billing/verify", { method: "POST", body: resp }));
      } catch (e) {
        done.onError(e);
      }
    },
  });
  rzp.on("payment.failed", (resp) => done.onError(new Error(`Payment failed: ${resp.error?.description || resp.error?.reason || "please try again"}`)));
  rzp.open();
}

function loadCheckout(): Promise<void> {
  return new Promise((resolve, reject) => {
    if (window.Razorpay) return resolve();
    const s = document.createElement("script");
    s.src = "https://checkout.razorpay.com/v1/checkout.js";
    s.onload = () => resolve();
    s.onerror = () => reject(new Error("Could not load Razorpay checkout"));
    document.body.appendChild(s);
  });
}

type Credits = {
  billing_mode: "plan" | "prepaid";
  balance_minor: number;
  low_balance: boolean;
  minutes_left: { premium: number; standard: number };
  spent_24h_minor: number;
  calls_30d: { count: number; spent_minor: number };
  last_topup: { amount_minor: number; at: string } | null;
  rates: { standard_per_min_minor: number; premium_per_min_minor: number; block_seconds: number; number_monthly_minor: number; min_topup_minor: number };
};
type Spending = { spent_minor: number; calls: number; minutes: number; avg_per_call_minor: number | null; avg_call_seconds: number | null; agents: { agent_id: string | null; agent_name: string; spent_minor: number; share: number; calls: number; minutes: number; per_call_minor: number }[] };
type Entry = { id: string; entry_type: string; amount_minor: number; balance_after_minor: number; description: string; created_at: string };

function CreditsPanel({ onMessage }: { onMessage: (m: string) => void }) {
  const { can } = useAuth();
  const c = useApi<Credits>("/billing/credits");
  const [tab, setTab] = useState<"overview" | "statement">("overview");
  const [days, setDays] = useState(30);
  const spending = useApi<Spending>(c.data?.billing_mode === "prepaid" ? `/billing/credits/spending?days=${days}` : null);
  const statement = useApi<{ items: Entry[]; total: number }>(c.data?.billing_mode === "prepaid" && tab === "statement" ? "/billing/credits/statement?limit=100" : null);
  const [amount, setAmount] = useState(1000);
  const [error, setError] = useState<unknown>(null);
  if (!c.data) return c.error ? <ErrorBox error={c.error} /> : null;
  const d = c.data;
  const setMode = async (mode: "plan" | "prepaid") => {
    setError(null);
    try {
      await api("/billing/credits/mode", { method: "POST", body: { billing_mode: mode } });
      c.refetch();
    } catch (e) {
      setError(e);
    }
  };
  const topup = async () => {
    setError(null);
    try {
      const order = await api<Order>("/billing/credits/topup", { method: "POST", body: { amount_minor: amount * 100 } });
      await openCheckout(order, `${amount} call credits`, {
        onVerified: (r) => {
          onMessage(r.status === "captured" ? "Payment confirmed. Credits added." : `${r.message} Credits appear as soon as Razorpay confirms.`);
          c.refetch();
        },
        onCancel: () => onMessage("Payment cancelled. No money was taken."),
        onError: setError,
      });
    } catch (e) {
      setError(e);
    }
  };
  return (
    <section id="credits" className="mb-8" aria-label="Credits">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-lg font-semibold">Credits · pay as you go</h2>
          <p className="text-sm text-muted">1 credit = ₹1. Credits never expire. Prices exclude 18% GST.</p>
        </div>
        {can("billing:write") && (
          <div className="flex rounded-lg border border-line bg-white p-0.5 text-sm" role="radiogroup" aria-label="How talk time is paid">
            {(["plan", "prepaid"] as const).map((m) => (
              <button key={m} role="radio" aria-checked={d.billing_mode === m} onClick={() => setMode(m)} className={`rounded-md px-3 py-1.5 ${d.billing_mode === m ? "bg-brand-600 font-medium text-white" : "text-muted"}`}>
                {m === "plan" ? "Plan minutes" : "Prepaid credits"}
              </button>
            ))}
          </div>
        )}
      </div>
      <ErrorBox error={error} />
      {d.billing_mode === "plan" ? (
        <p className="card text-sm text-muted">Talk time currently comes from your plan&apos;s included minutes. Switch to prepaid credits to pay per minute of conversation; nobody answering costs nothing.</p>
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-4">
            <Stat label="Credits balance" value={<>{(d.balance_minor / 100).toLocaleString("en-IN", { maximumFractionDigits: 2 })} {d.low_balance && <Badge tone="orange">Low balance</Badge>}</>} hint={`≈ ${Math.floor(d.minutes_left.premium)}–${Math.floor(d.minutes_left.standard)} min of calls`} />
            <Stat label="Spent · 24 hours" value={fmtINR(d.spent_24h_minor)} hint="Everything taken from your balance" />
            <Stat label="Calls · 30 days" value={fmtINR(d.calls_30d.spent_minor)} hint={`${d.calls_30d.count} charged calls`} />
            <Stat label="Last top-up" value={d.last_topup ? fmtINR(d.last_topup.amount_minor) : "—"} hint={d.last_topup ? fmtDate(d.last_topup.at) : "No top-ups yet"} />
          </div>
          {can("billing:write") && (
            <div className="card mt-4 flex flex-wrap items-end gap-2">
              <div>
                <span className="label">Add credits</span>
                <div className="flex gap-1">{[500, 1000, 2500, 5000].map((v) => <button key={v} className={amount === v ? "btn-primary" : "btn-secondary"} onClick={() => setAmount(v)}>₹{v.toLocaleString("en-IN")}</button>)}</div>
              </div>
              <label className="text-sm"><span className="label">Custom (₹)</span><input type="number" className="input w-32" min={d.rates.min_topup_minor / 100} value={amount} onChange={(e) => setAmount(Number(e.target.value) || 0)} /></label>
              <button className="btn-primary" disabled={amount * 100 < d.rates.min_topup_minor} onClick={topup}>Pay {fmtINR(Math.round(amount * 118))} incl. GST</button>
            </div>
          )}
          <div className="mt-4 flex gap-4 border-b border-line text-sm" role="tablist">
            {(["overview", "statement"] as const).map((t) => <button key={t} role="tab" aria-selected={tab === t} className={`-mb-px border-b-2 px-1 pb-2 capitalize ${tab === t ? "border-brand-600 font-medium text-brand-700" : "border-transparent text-muted"}`} onClick={() => setTab(t)}>{t}</button>)}
          </div>
          {tab === "overview" ? (
            <div className="mt-4 grid gap-4 lg:grid-cols-3">
              <div className="card lg:col-span-2">
                <div className="mb-3 flex items-center justify-between"><div><h3 className="font-semibold">Spending by employee</h3><p className="text-xs text-muted">Where your credits went</p></div>
                  <div className="flex rounded-lg border border-line p-0.5 text-xs">{[7, 30, 90].map((n) => <button key={n} className={`rounded px-2 py-1 ${days === n ? "bg-brand-50 font-medium text-brand-700" : "text-muted"}`} onClick={() => setDays(n)}>{n} days</button>)}</div>
                </div>
                {spending.data && (
                  <>
                    <div className="mb-3 grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
                      <div><div className="text-xs text-muted">Spent</div><b>{fmtINR(spending.data.spent_minor)}</b></div>
                      <div><div className="text-xs text-muted">Calls</div><b>{spending.data.calls}</b></div>
                      <div><div className="text-xs text-muted">Average per call</div><b>{spending.data.avg_per_call_minor != null ? fmtINR(spending.data.avg_per_call_minor) : "—"}</b></div>
                      <div><div className="text-xs text-muted">Average call length</div><b>{spending.data.avg_call_seconds != null ? `${spending.data.avg_call_seconds}s` : "—"}</b><div className="text-xs text-muted">{spending.data.minutes} min of talk</div></div>
                    </div>
                    {spending.data.agents.length ? (
                      <Table head={["Employee", "Spent", "Share", "Calls", "Minutes", "Per call"]}>
                        {spending.data.agents.map((a) => <tr key={a.agent_id ?? "none"}><td className="td">{a.agent_name}</td><td className="td">{fmtINR(a.spent_minor)}</td><td className="td">{Math.round(a.share * 100)}%</td><td className="td">{a.calls}</td><td className="td">{a.minutes}</td><td className="td">{fmtINR(a.per_call_minor)}</td></tr>)}
                      </Table>
                    ) : <p className="py-6 text-center text-sm text-muted">No charged calls in the last {days} days.</p>}
                    <p className="mt-2 text-xs text-muted">Calls are billed in {d.rates.block_seconds}-second blocks, so total spend divided by talk time is a little above the per-minute rate. Unanswered calls are never charged.</p>
                  </>
                )}
              </div>
              <aside className="card text-sm">
                <h3 className="font-semibold">What calls cost</h3>
                <p className="mb-3 text-xs text-muted">Talk time is charged per minute, by the voice each employee uses.</p>
                <div className="grid grid-cols-2 gap-2">
                  <div className="rounded-lg border border-line p-2"><b className="text-lg">{fmtINR(d.rates.standard_per_min_minor)}</b>/min<div className="text-xs text-muted">Standard · more natural</div></div>
                  <div className="rounded-lg border border-line p-2"><b className="text-lg">{fmtINR(d.rates.premium_per_min_minor)}</b>/min<div className="text-xs text-muted">Premium · most lifelike</div></div>
                </div>
                <ul className="mt-3 space-y-2 rounded-lg bg-emerald-50 p-3 text-xs text-emerald-900">
                  <li><b>Nobody picks up? You pay ₹0.</b> Ringing, busy and unanswered calls cost nothing.</li>
                  <li><b>Billed in {d.rates.block_seconds}-second blocks.</b> A 25-second call costs half a minute; a 40-second call costs one minute.</li>
                  <li><b>Incoming calls too.</b> Minutes your employee spends answering your number use credits at the same rate.</li>
                </ul>
                <div className="mt-3 flex justify-between border-t border-line pt-3"><span>A phone number</span><b>{fmtINR(d.rates.number_monthly_minor)}/mo</b></div>
                <p className="mt-2 text-xs text-muted">When the balance runs out, new calls are blocked until you add credits.</p>
              </aside>
            </div>
          ) : (
            <div className="mt-4">
              <div className="mb-2 flex justify-end"><button className="btn-secondary" onClick={() => download("/billing/credits/statement.csv", "kokila-credit-statement.csv").catch(setError)}>Download CSV</button></div>
              {statement.data?.items.length ? (
                <Table head={["Date", "Type", "Description", "Amount", "Balance"]}>
                  {statement.data.items.map((e) => <tr key={e.id}><td className="td">{fmtDate(e.created_at)}</td><td className="td"><Badge>{e.entry_type.replace("_", " ")}</Badge></td><td className="td text-xs">{e.description}</td><td className={`td font-medium ${e.amount_minor < 0 ? "text-red-600" : "text-emerald-600"}`}>{e.amount_minor < 0 ? "−" : "+"}{fmtINR(Math.abs(e.amount_minor))}</td><td className="td">{fmtINR(e.balance_after_minor)}</td></tr>)}
                </Table>
              ) : <p className="text-sm text-muted">No credit movements yet.</p>}
            </div>
          )}
        </>
      )}
    </section>
  );
}

/** Public test demo: show the shared demo pool; buying credits and plans is switched off. */
function DemoBilling() {
  const c = useApi<Credits>("/billing/credits");
  const info = useDemoInfo();
  const seconds = info?.limits?.person_seconds ?? 60;
  return (
    <div className="max-w-3xl">
      <PageHeader title="Demo credits" subtitle="This is a test demo of Kokila. Payments are switched off here." />
      <ErrorBox error={c.error} />
      <div className="grid gap-4 sm:grid-cols-2">
        <Stat label="Shared demo credits left" value={c.data ? fmtINR(c.data.balance_minor) : "…"} hint="Shared by everyone trying this demo" />
        <Stat label="Your free test call" value={`Up to ${seconds} seconds`} hint="One per person, phone number and browser" />
      </div>
      <div className="card mt-4 text-sm">
        <h2 className="mb-1 font-semibold">Buying credits isn&apos;t available in the test demo</h2>
        <p className="text-muted">When the demo credits run out, test calls pause for everyone. {goLiveMessage(info)}</p>
      </div>
    </div>
  );
}

export default function Billing() {
  const demo = useDemoInfo();
  if (isPublicDemo(demo)) return <DemoBilling />;
  return <FullBilling />;
}

function FullBilling() {
  const { can } = useAuth();
  const sub = useApi<Sub>("/billing/subscription");
  const plans = useApi<Plan[]>("/billing/plans");
  const payments = useApi<Page<Payment>>("/billing/payments");
  const invoices = useApi<Page<Invoice>>("/billing/invoices");
  const [error, setError] = useState<unknown>(null);
  const [msg, setMsg] = useState<string | null>(null);

  const buy = async (code: string) => {
    setError(null);
    setMsg(null);
    try {
      const order = await api<Order>("/billing/checkout", { method: "POST", body: { plan_code: code } });
      await openCheckout(order, `Plan: ${code}`, {
        onVerified: (r) => {
          setMsg(r.message);
          payments.refetch();
          sub.refetch();
        },
        onCancel: () => setMsg("Payment cancelled. No money was taken."),
        onError: setError,
      });
    } catch (e) {
      setError(e);
    }
  };

  if (sub.isLoading) return <Loading />;
  const s = sub.data;
  return (
    <div>
      <PageHeader title="Credits & billing" subtitle="Plans activate only after Razorpay confirms payment capture via a signed webhook. Prices exclude 18% GST." />
      <ErrorBox error={error || sub.error} />
      {msg && <div className="mb-3 rounded-lg bg-green-50 px-4 py-2 text-sm text-green-700">{msg}</div>}
      <CreditsPanel onMessage={setMsg} />
      {s && (
        <div className="grid gap-4 sm:grid-cols-3">
          <Stat label="Current plan" value={<>{s.plan.name} <Badge>{s.status}</Badge></>} hint={`Period ends ${fmtDate(s.current_period_end)}`} />
          <Stat label="Minutes used" value={`${s.minutes_used} / ${s.minutes_included}`} hint="Billable minutes are rounded up per call" />
          <Stat label="Limits" value={`${s.plan.max_agents} agents`} hint={`${s.plan.max_concurrent_calls} concurrent calls · ${s.plan.max_users} users`} />
        </div>
      )}
      {s && !s.billing_configured && <p className="mt-3 text-sm text-muted">{demoMessage() ?? "Online payments are not configured on this deployment yet."}</p>}
      <h2 className="mb-3 mt-8 font-semibold">Plans</h2>
      {plans.data?.length ? (
        <div className="grid gap-4 md:grid-cols-3">
          {plans.data.map((p) => (
            <div key={p.id} className={`card ${s?.plan.code === p.code ? "border-brand-500" : ""}`}>
              <div className="font-semibold">{p.name}</div>
              <div className="mt-1 text-2xl font-bold">{fmtINR(p.price_minor)}<span className="text-sm font-normal text-muted">/month</span></div>
              <ul className="mt-3 space-y-1 text-sm text-muted">
                <li>{p.included_minutes} minutes included</li>
                <li>{p.overage_per_minute_minor != null ? `Overage ${fmtINR(p.overage_per_minute_minor)}/min` : "Hard cap, no overage"}</li>
                <li>{p.max_agents} agents · {p.max_concurrent_calls} concurrent calls · {p.max_users} users</li>
                <li>Outbound campaigns: {p.features.outbound ? "yes" : "no"}</li>
              </ul>
              {can("billing:write") && p.price_minor > 0 && s?.plan.code !== p.code && <button className="btn-primary mt-4 w-full" onClick={() => buy(p.code)}>Choose {p.name}</button>}
            </div>
          ))}
        </div>
      ) : <Empty title="No public plans published yet" body="Plans are configured by the platform administrator." />}
      <div className="mt-8 grid gap-6 lg:grid-cols-2">
        <div>
          <h2 className="mb-3 font-semibold">Invoices</h2>
          {invoices.data?.items.length ? (
            <Table head={["Number", "Period", "GST", "Total", "Status"]}>
              {invoices.data.items.map((i) => <tr key={i.id}><td className="td font-mono text-xs">{i.number}</td><td className="td text-xs">{fmtDate(i.period_start)} – {fmtDate(i.period_end)}</td><td className="td">{fmtINR(i.tax_minor)}</td><td className="td">{fmtINR(i.total_minor)}</td><td className="td"><Badge>{i.status.replace(/_/g, " ")}</Badge></td></tr>)}
            </Table>
          ) : <p className="text-sm text-muted">No invoices yet.</p>}
        </div>
        <div>
          <h2 className="mb-3 font-semibold">Payment history</h2>
          {payments.data?.items.length ? (
            <Table head={["Order", "Amount", "Status", "Date"]}>
              {payments.data.items.map((p) => <tr key={p.id}><td className="td font-mono text-xs">{p.razorpay_order_id}</td><td className="td">{fmtINR(p.amount_minor)}</td><td className="td"><Badge>{p.status.replace(/_/g, " ")}</Badge></td><td className="td">{fmtDate(p.created_at)}</td></tr>)}
            </Table>
          ) : <p className="text-sm text-muted">No payments yet.</p>}
        </div>
      </div>
    </div>
  );
}

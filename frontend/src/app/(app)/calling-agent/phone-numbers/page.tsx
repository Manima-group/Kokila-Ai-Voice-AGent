"use client";

import { useState } from "react";

import { Badge, Empty, ErrorBox, Field, Loading, Modal, PageHeader, Table } from "@/components/ui";
import { useApi, useMutate } from "@/hooks/useApi";
import { fmtINR } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type { Agent, PhoneNumber } from "@/types";

type StoreNumber = { id: string; e164: string; number_type: string; region: string | null; monthly_fee_minor: number };
type Store = { enabled: boolean; numbers: StoreNumber[] };

export default function PhoneNumbers() {
  const { can } = useAuth();
  const nums = useApi<PhoneNumber[]>("/phone-numbers");
  const agents = useApi<Agent[]>("/agents");
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState({ e164: "", label: "", number_type: "service", inbound_agent_id: "", outbound_enabled: false });
  const add = useMutate("POST", "/phone-numbers", ["/phone-numbers"]);
  const patch = useMutate<{ id: string; body: Record<string, unknown> }>("PATCH", (b) => `/phone-numbers/${b.id}`, ["/phone-numbers"], (b) => b.body);
  const agentName = (id: string | null) => agents.data?.find((a) => a.id === id)?.name ?? "—";
  const store = useApi<Store>("/phone-numbers/store");
  const [shop, setShop] = useState(false);
  const [rentAgent, setRentAgent] = useState("");
  const rent = useMutate<{ id: string }>("POST", (b) => `/phone-numbers/store/${b.id}/rent`, ["/phone-numbers"], () => ({ inbound_agent_id: rentAgent || null, outbound_enabled: true }));
  const release = useMutate<{ id: string }>("POST", (b) => `/phone-numbers/${b.id}/release`, ["/phone-numbers"], () => undefined);
  const fromStore = !!store.data?.enabled;

  return (
    <div>
      <PageHeader title="Phone numbers" subtitle={fromStore ? "Get a business number from Kokila. Rental is paid from your credits; incoming calls go to the agent you pick." : "Business numbers provisioned with your voice provider. Inbound calls route to the assigned agent."}
        actions={can("phone_numbers:write") && (fromStore
          ? <button className="btn-primary" onClick={() => setShop(true)}>Get a number</button>
          : <button className="btn-primary" onClick={() => setOpen(true)}>Add number</button>)} />
      <ErrorBox error={patch.error ?? release.error} />
      {nums.isLoading ? <Loading /> : nums.data?.length ? (
        <Table head={["Number", "Label", "Type", "Inbound agent", "Outbound", "Status", ""]}>
          {nums.data.map((n) => (
            <tr key={n.id}>
              <td className="td font-mono">{n.e164}</td>
              <td className="td">{n.label ?? "—"}</td>
              <td className="td">{n.number_type}</td>
              <td className="td">
                {can("phone_numbers:write") ? (
                  <select className="input" value={n.inbound_agent_id ?? ""} onChange={(e) => patch.mutate({ id: n.id, body: { inbound_agent_id: e.target.value || null } })}>
                    <option value="">None</option>
                    {agents.data?.filter((a) => a.status === "published").map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
                  </select>
                ) : agentName(n.inbound_agent_id)}
              </td>
              <td className="td">{n.outbound_enabled ? <Badge tone="green">enabled</Badge> : <Badge>disabled</Badge>}</td>
              <td className="td"><Badge>{n.status}</Badge></td>
              <td className="td">{fromStore && n.provider === "sarvam" && can("phone_numbers:write") && (
                <button className="btn-secondary" disabled={release.isPending} onClick={() => {
                  if (window.confirm(`Give up ${n.e164}? It stops taking calls now and may be rented by someone else.`)) release.mutate({ id: n.id });
                }}>Release</button>
              )}</td>
            </tr>
          ))}
        </Table>
      ) : <Empty title="No numbers yet" body={fromStore ? "Get a number to start calling and receiving calls." : "Add a number you have purchased or ported to your voice provider account."} />}
      <Modal open={shop} title="Get a number" onClose={() => setShop(false)}>
        <div className="space-y-3">
          <ErrorBox error={rent.error} />
          <Field label="Answer incoming calls with" hint="You can change this later">
            <select className="input" value={rentAgent} onChange={(e) => setRentAgent(e.target.value)}>
              <option value="">No agent yet (line stays closed)</option>
              {agents.data?.filter((a) => a.status === "published").map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
            </select>
          </Field>
          {store.data?.numbers.length ? (
            <ul className="divide-y divide-line rounded-lg border border-line">
              {store.data.numbers.map((s) => (
                <li key={s.id} className="flex items-center justify-between gap-3 p-3 text-sm">
                  <div>
                    <div className="font-mono">{s.e164}</div>
                    <div className="text-xs text-muted">{s.number_type}{s.region ? ` · ${s.region}` : ""} · {fmtINR(s.monthly_fee_minor)} / 30 days</div>
                  </div>
                  <button className="btn-primary" disabled={rent.isPending} onClick={() => rent.mutate({ id: s.id }, { onSuccess: () => { setShop(false); store.refetch(); } })}>Rent</button>
                </li>
              ))}
            </ul>
          ) : <p className="text-sm text-muted">No numbers are available right now. Please contact support.</p>}
        </div>
      </Modal>
      <Modal open={open} title="Add phone number" onClose={() => setOpen(false)}>
        <div className="space-y-3">
          <ErrorBox error={add.error} />
          <Field label="Number"><input className="input" value={form.e164} onChange={(e) => setForm({ ...form, e164: e.target.value })} placeholder="+91 80 4123 4567" /></Field>
          <Field label="Label"><input className="input" value={form.label} onChange={(e) => setForm({ ...form, label: e.target.value })} /></Field>
          <Field label="Number type" hint="India: 1600-series for service/transactional, 140-series for promotional calls">
            <select className="input" value={form.number_type} onChange={(e) => setForm({ ...form, number_type: e.target.value })}>
              <option value="service">Service / transactional</option><option value="promotional">Promotional</option><option value="other">Other</option>
            </select>
          </Field>
          <Field label="Inbound agent">
            <select className="input" value={form.inbound_agent_id} onChange={(e) => setForm({ ...form, inbound_agent_id: e.target.value })}>
              <option value="">None</option>
              {agents.data?.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
            </select>
          </Field>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={form.outbound_enabled} onChange={(e) => setForm({ ...form, outbound_enabled: e.target.checked })} /> Allow outbound campaigns from this number</label>
          <button className="btn-primary" disabled={add.isPending} onClick={() => add.mutate({ ...form, inbound_agent_id: form.inbound_agent_id || null, label: form.label || null }, { onSuccess: () => setOpen(false) })}>Save</button>
        </div>
      </Modal>
    </div>
  );
}

"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { useForm, useWatch } from "react-hook-form";
import { z } from "zod";

import { Badge, ErrorBox, Field, Loading, PageHeader } from "@/components/ui";
import { useApi } from "@/hooks/useApi";
import { api } from "@/lib/api";

type Templates = { templates: Record<string, { label: string; tools: string[] }>; languages: Record<string, string> };
type Draft = {
  generated_by: string;
  template: string;
  name: string;
  channel: "instant" | "bulk" | "inbound";
  languages: string[];
  natural_spoken: boolean;
  greeting: string;
  instructions: string;
  allowed_tools: string[];
  outcome_fields: string[];
  call_flow: string[];
};
const CHANNEL_LABEL = { instant: "Instant: calls new leads in seconds", bulk: "Bulk: works through a list", inbound: "Inbound: answers your number" };

const schema = z.object({
  name: z.string().min(2, "Name required").max(120),
  description: z.string().max(500).optional(),
  template: z.string().min(1, "Pick a template"),
  channel: z.enum(["instant", "bulk", "inbound"]),
  voice_tier: z.enum(["standard", "premium"]),
});
type Form = z.infer<typeof schema>;

function readDraft(): Draft | null {
  if (typeof window === "undefined") return null;
  try {
    return JSON.parse(sessionStorage.getItem("kokila.agentDraft") ?? "null");
  } catch {
    return null;
  }
}

function DraftReview({ draft, templates }: { draft: Draft; templates: Templates }) {
  const router = useRouter();
  const [d, setD] = useState({ ...draft, voice_tier: "standard" as "standard" | "premium", outcome_text: draft.outcome_fields.join(", ") });
  const [error, setError] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);
  const create = async () => {
    setError(null);
    setSaving(true);
    try {
      const a = await api<{ id: string }>("/agents", {
        method: "POST",
        body: {
          name: d.name,
          template: d.template,
          channel: d.channel,
          voice_tier: d.voice_tier,
          description: `Drafted from: ${draft.instructions.split("\n")[0].slice(0, 400)}`,
          config: {
            languages: d.languages,
            greeting: d.greeting,
            instructions: d.instructions,
            allowed_tools: d.allowed_tools,
            outcome_fields: d.outcome_text.split(",").map((s) => s.trim().toLowerCase().replace(/[^a-z0-9_]+/g, "_")).filter(Boolean).slice(0, 20),
            natural_spoken: d.natural_spoken,
          },
        },
      });
      sessionStorage.removeItem("kokila.agentDraft");
      router.push(`/calling-agent/agents/${a.id}?created=1`);
    } catch (e) {
      setError(e);
    } finally {
      setSaving(false);
    }
  };
  return (
    <div className="max-w-3xl">
      <PageHeader title="Review your AI employee" subtitle="Nothing is live yet. Edit anything, create the draft, then test it on a call before publishing." />
      <div className="mb-4 text-sm">
        {d.generated_by.startsWith("llm:") ? (
          <Badge tone="green">Written by AI from your description</Badge>
        ) : (
          <div className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-amber-900">
            No AI model is configured on this deployment, so this draft starts from the closest template (<b>{templates.templates[d.template]?.label}</b>) with your description added. Review it carefully.
          </div>
        )}
      </div>
      <div className="card space-y-4">
        <ErrorBox error={error} />
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Name"><input className="input" value={d.name} onChange={(e) => setD({ ...d, name: e.target.value })} /></Field>
          <Field label="Main job">
            <select className="input" value={d.channel} onChange={(e) => setD({ ...d, channel: e.target.value as Draft["channel"] })}>
              {Object.entries(CHANNEL_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </Field>
          <div className="space-y-2">
            <Field label="Main language">
              <select className="input" value={d.languages[0]} onChange={(e) => {
                const main = e.target.value;
                const alsoEn = d.languages.includes("en") && main !== "en";
                setD({ ...d, languages: alsoEn ? [main, "en"] : [main] });
              }}>
                {Object.entries(templates.languages).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
            </Field>
            {d.languages[0] !== "en" && (
              <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={d.languages.includes("en")} onChange={(e) => setD({ ...d, languages: e.target.checked ? [d.languages[0], "en"] : [d.languages[0]] })} /> Also understands and switches to English</label>
            )}
          </div>
          <div className="space-y-3">
            <Field label="Voice" hint="Premium voices sound more lifelike and cost more per minute on prepaid credits">
              <select className="input" value={d.voice_tier} onChange={(e) => setD({ ...d, voice_tier: e.target.value as "standard" | "premium" })}>
                <option value="standard">Standard · more natural</option>
                <option value="premium">Premium · most lifelike</option>
              </select>
            </Field>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={d.natural_spoken} onChange={(e) => setD({ ...d, natural_spoken: e.target.checked })} /> Natural spoken style</label>
          </div>
        </div>
        <Field label="Opening line"><textarea className="input" rows={2} value={d.greeting} onChange={(e) => setD({ ...d, greeting: e.target.value })} /></Field>
        <Field label="What it does (instructions)"><textarea className="input font-mono text-xs" rows={10} value={d.instructions} onChange={(e) => setD({ ...d, instructions: e.target.value })} /></Field>
        <Field label="Details to capture on every call" hint="Comma separated, e.g. budget, preferred_area"><input className="input" value={d.outcome_text} onChange={(e) => setD({ ...d, outcome_text: e.target.value })} /></Field>
        <div className="text-xs text-muted">Actions: {d.allowed_tools.map((t) => t.replaceAll("_", " ")).join(" · ")}. Every agent says it is an AI assistant and honours opt-outs.</div>
        <div className="flex justify-between">
          <button className="btn-secondary" onClick={() => router.push("/calling-agent")}>Back</button>
          <button className="btn-primary" disabled={saving || d.name.length < 2 || !d.languages.length} onClick={create}>{saving ? "Creating…" : "Create draft agent"}</button>
        </div>
      </div>
    </div>
  );
}

function TemplateFlow({ templates }: { templates: Templates }) {
  const router = useRouter();
  const [step, setStep] = useState(1);
  const [error, setError] = useState<unknown>(null);
  const { register, handleSubmit, control, setValue, formState } = useForm<Form>({ resolver: zodResolver(schema), defaultValues: { template: "", channel: "bulk", voice_tier: "standard" } });
  const template = useWatch({ control, name: "template" });
  const submit = handleSubmit(async (v) => {
    setError(null);
    try {
      const a = await api<{ id: string }>("/agents", { method: "POST", body: v });
      router.push(`/calling-agent/agents/${a.id}?created=1`);
    } catch (e) {
      setError(e);
    }
  });
  return (
    <div className="max-w-3xl">
      <PageHeader title="Create a voice agent" subtitle={`Step ${step} of 2`} />
      <ErrorBox error={error} />
      {step === 1 && (
        <div>
          <div className="grid gap-3 sm:grid-cols-2">
            {Object.entries(templates.templates).map(([key, tpl]) => (
              <button type="button" key={key} onClick={() => setValue("template", key, { shouldValidate: true })}
                className={`card text-left transition ${template === key ? "border-brand-500 ring-2 ring-brand-100" : "hover:border-brand-200"}`}>
                <div className="font-medium">{tpl.label}</div>
                <div className="mt-1 text-xs text-muted">Tools: {tpl.tools.join(", ").replace(/_/g, " ")}</div>
              </button>
            ))}
          </div>
          <div className="mt-6 flex justify-end"><button className="btn-primary" disabled={!template} onClick={() => setStep(2)}>Continue</button></div>
        </div>
      )}
      {step === 2 && (
        <form onSubmit={submit} className="card space-y-4" noValidate>
          <Field label="Agent name" error={formState.errors.name?.message}><input className="input" {...register("name")} placeholder="e.g. Admissions Desk" /></Field>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Main job"><select className="input" {...register("channel")}>{Object.entries(CHANNEL_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></Field>
            <Field label="Voice"><select className="input" {...register("voice_tier")}><option value="standard">Standard</option><option value="premium">Premium</option></select></Field>
          </div>
          <Field label="Description"><textarea className="input" rows={3} {...register("description")} /></Field>
          <p className="text-sm text-muted">The template pre-fills greeting, instructions and tools. You can edit languages, voice, knowledge and rules on the next screen before publishing.</p>
          <div className="flex justify-between">
            <button type="button" className="btn-secondary" onClick={() => setStep(1)}>Back</button>
            <button className="btn-primary" disabled={formState.isSubmitting}>Create draft</button>
          </div>
        </form>
      )}
    </div>
  );
}

function NewAgentInner() {
  const params = useSearchParams();
  const t = useApi<Templates>("/agents/templates");
  const [draft] = useState<Draft | null>(() => (params.get("draft") ? readDraft() : null));
  if (t.isLoading || !t.data) return t.error ? <ErrorBox error={t.error} /> : <Loading />;
  return draft ? <DraftReview draft={draft} templates={t.data} /> : <TemplateFlow templates={t.data} />;
}

export default function NewAgent() {
  return (
    <Suspense fallback={<Loading />}>
      <NewAgentInner />
    </Suspense>
  );
}

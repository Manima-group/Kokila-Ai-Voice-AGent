"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";

import { Icon, type IconName } from "@/components/icons";
import { Badge, ErrorBox, Loading, Stat, Table } from "@/components/ui";
import { useApi } from "@/hooks/useApi";
import { api, fmtDate } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type { Call, Page } from "@/types";

const LANGS: [string, string, string][] = [
  ["en", "English", "en-IN"],
  ["hi", "Hindi", "hi-IN"],
  ["te", "Telugu", "te-IN"],
  ["ta", "Tamil", "ta-IN"],
  ["kn", "Kannada", "kn-IN"],
  ["ml", "Malayalam", "ml-IN"],
  ["mr", "Marathi", "mr-IN"],
];
const CHANNELS: { key: "instant" | "bulk" | "inbound"; title: string; body: string; icon: IconName; example: string }[] = [
  { key: "instant", title: "Instant", body: "Calls new leads in seconds", icon: "bolt", example: "Call every new enquiry from my Instagram ad, ask what they need, and book a site visit." },
  { key: "bulk", title: "Bulk", body: "Works through a list", icon: "megaphone", example: "Call my list of last year's students, remind them admissions are open and book a counselling slot." },
  { key: "inbound", title: "Inbound", body: "Answers your incoming calls", icon: "phone", example: "Answer calls to my clinic, tell people our timings and book doctor appointments." },
];
const GALLERY: { title: string; body: string; icon: IconName; prompt: string; channel: "instant" | "bulk" | "inbound" }[] = [
  { title: "BFSI", body: "Loan and insurance leads, EMI reminders, KYC and renewals", icon: "card", channel: "instant", prompt: "Call new loan enquiries, confirm the amount and monthly income, and book a call with an advisor." },
  { title: "Real estate", body: "Site visits, plot and flat enquiries, follow-ups", icon: "home", channel: "instant", prompt: "Call every new property enquiry, ask budget, BHK and preferred area, and book a site visit." },
  { title: "Coaching & tuition", body: "Admission enquiries, demo classes, fee follow-ups", icon: "users", channel: "instant", prompt: "Call new admission enquiries, ask which course and batch they want, and book a free demo class." },
  { title: "Hospital & clinic", body: "Appointments, reminders, timings and directions", icon: "calendar", channel: "inbound", prompt: "Answer calls to my clinic, share timings and book doctor appointments. Never give medical advice." },
  { title: "Car & bike dealership", body: "Test drives, service bookings, new-model leads", icon: "target", channel: "instant", prompt: "Call new car enquiries, ask model, fuel type and budget, and book a test drive." },
  { title: "Interiors & construction", body: "Design consultations, site measurements, quotes", icon: "bot", channel: "bulk", prompt: "Call my list of interior design leads, ask rooms, budget and possession date, and book a free design consultation." },
];

type Recog = { lang: string; interimResults: boolean; continuous: boolean; start: () => void; stop: () => void; onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null; onend: (() => void) | null; onerror: (() => void) | null };

function Composer() {
  const router = useRouter();
  const { me, can } = useAuth();
  const [text, setText] = useState("");
  const [langChoice, setLang] = useState<string | null>(null);
  const [natural, setNatural] = useState(true);
  const [channel, setChannel] = useState<"instant" | "bulk" | "inbound">("instant");
  const [busy, setBusy] = useState(false);
  const [listening, setListening] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const recRef = useRef<Recog | null>(null);
  const settings = useApi<{ default_language: string }>("/workspace/calling-settings");
  const lang = langChoice ?? settings.data?.default_language ?? "en";

  const speechSupported = typeof window !== "undefined" && ("SpeechRecognition" in window || "webkitSpeechRecognition" in window);
  const toggleMic = () => {
    if (listening) return recRef.current?.stop();
    const W = window as unknown as { SpeechRecognition?: new () => Recog; webkitSpeechRecognition?: new () => Recog };
    const C = W.SpeechRecognition ?? W.webkitSpeechRecognition;
    if (!C) return;
    const r = new C();
    r.lang = LANGS.find((l) => l[0] === lang)?.[2] ?? "en-IN";
    r.interimResults = false;
    r.continuous = true;
    r.onresult = (e) => {
      const said = Array.from(e.results).map((x) => x[0].transcript).join(" ");
      setText((t) => (t ? `${t} ${said}` : said).slice(0, 2000));
    };
    r.onend = () => setListening(false);
    r.onerror = () => setListening(false);
    recRef.current = r;
    setListening(true);
    r.start();
  };

  const go = async () => {
    setError(null);
    setBusy(true);
    try {
      const draft = await api("/agents/draft", { method: "POST", body: { description: text, channel, language: lang, natural_spoken: natural } });
      sessionStorage.setItem("kokila.agentDraft", JSON.stringify(draft));
      router.push("/calling-agent/agents/new?draft=1");
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  const placeholder = CHANNELS.find((c) => c.key === channel)!.example;
  const first = me?.full_name?.split(" ")[0];
  return (
    <section className="rounded-2xl bg-gradient-to-br from-zinc-900 via-zinc-800 to-brand-900 p-5 text-white shadow-lg md:p-7" aria-label="Describe your AI employee">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-lg font-semibold md:text-xl">What should your AI employee do{first ? `, ${first}` : ""}?</h1>
        <label className="flex items-center gap-1 text-lg font-semibold text-brand-300">
          <span className="text-white/60">in</span>
          <select className="cursor-pointer rounded-md bg-transparent font-semibold text-brand-300 outline-none focus:ring-2 focus:ring-brand-400" value={lang} onChange={(e) => setLang(e.target.value)} aria-label="Language">
            {LANGS.map(([k, label]) => <option key={k} value={k} className="text-ink">{label}</option>)}
          </select>
        </label>
        <label className="flex items-center gap-2 text-sm text-white/80">
          <input type="checkbox" checked={natural} onChange={(e) => setNatural(e.target.checked)} className="accent-brand-500" /> Natural spoken
        </label>
      </div>
      <div className="mt-4 rounded-xl border border-white/15 bg-white/5 p-3 focus-within:border-brand-400">
        <textarea className="h-28 w-full resize-none bg-transparent text-base text-white placeholder:text-white/40 outline-none" placeholder={placeholder} value={text} onChange={(e) => setText(e.target.value)} maxLength={2000} aria-label="Job description" />
        <div className="flex items-center justify-between gap-2">
          <a href="#templates" className="rounded-lg border border-white/15 px-3 py-1.5 text-sm text-white/80 hover:bg-white/10">Templates</a>
          <div className="flex items-center gap-2">
            {speechSupported && (
              <button type="button" onClick={toggleMic} className={`rounded-full border border-white/15 p-2 ${listening ? "bg-brand-600" : "hover:bg-white/10"}`} aria-label={listening ? "Stop dictation" : "Dictate the job"} aria-pressed={listening}>
                <Icon name="mic" />
              </button>
            )}
            <button className="rounded-lg bg-brand-500 px-4 py-2 text-sm font-semibold text-white hover:bg-brand-600 disabled:opacity-40" disabled={busy || text.trim().length < 10 || !can("agents:write")} onClick={go}>
              {busy ? "Drafting…" : "Continue →"}
            </button>
          </div>
        </div>
      </div>
      <ErrorBox error={error} />
      <div className="mt-3 grid gap-2 sm:grid-cols-3" role="radiogroup" aria-label="Main job">
        {CHANNELS.map((c) => (
          <button key={c.key} role="radio" aria-checked={channel === c.key} onClick={() => setChannel(c.key)}
            className={`flex items-center gap-3 rounded-xl border px-3 py-2.5 text-left ${channel === c.key ? "border-brand-400 bg-white/10" : "border-white/10 hover:bg-white/5"}`}>
            <span className={`rounded-lg p-2 ${channel === c.key ? "bg-white text-brand-600" : "bg-white/10"}`}><Icon name={c.icon} /></span>
            <span><span className="block text-sm font-semibold">{c.title}</span><span className="block text-xs text-white/60">{c.body}</span></span>
          </button>
        ))}
      </div>
    </section>
  );
}

type Steps = { steps: { key: string; title: string; done: boolean; href: string }[]; done: number; total: number };

function GettingStarted() {
  const q = useApi<Steps>("/workspace/getting-started");
  if (!q.data || q.data.done === q.data.total) return null;
  return (
    <section className="card mt-4" aria-label="Getting started">
      <div className="mb-3 flex items-center justify-between">
        <h2 className="font-semibold">Getting started</h2>
        <span className="text-sm text-muted">{q.data.done} of {q.data.total} done</span>
      </div>
      <div className="mb-3 h-2 overflow-hidden rounded-full bg-panel"><div className="h-full bg-brand-500" style={{ width: `${(q.data.done / q.data.total) * 100}%` }} /></div>
      <ol className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
        {q.data.steps.map((s, i) => (
          <li key={s.key}>
            <Link href={s.href} className={`flex items-center gap-3 rounded-lg border px-3 py-2 text-sm ${s.done ? "border-line text-muted" : "border-brand-200 hover:bg-brand-50"}`}>
              <span className={`flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-xs font-semibold ${s.done ? "bg-emerald-100 text-emerald-700" : "bg-brand-100 text-brand-700"}`}>{s.done ? "✓" : i + 1}</span>
              <span className={s.done ? "line-through" : "font-medium"}>{s.title}</span>
            </Link>
          </li>
        ))}
      </ol>
    </section>
  );
}

type Perf = { calls: number; connect_rate: number | null; conversion: number | null; leads: number; avg_call_seconds: number | null };
const pct = (v: number | null) => (v == null ? "—" : `${Math.round(v * 100)}%`);

export default function CallingHome() {
  const { can } = useAuth();
  const router = useRouter();
  const perf = useApi<Perf>(can("analytics:read") ? "/insights/performance?days=30" : null);
  const calls = useApi<Page<Call>>("/calls?limit=6");
  const pick = async (prompt: string, channel: string) => {
    try {
      const draft = await api("/agents/draft", { method: "POST", body: { description: prompt, channel, language: "en", natural_spoken: true } });
      sessionStorage.setItem("kokila.agentDraft", JSON.stringify(draft));
      router.push("/calling-agent/agents/new?draft=1");
    } catch {
      /* draft errors surface on the composer */
    }
  };
  return (
    <div>
      <Composer />
      <GettingStarted />
      {perf.data && (
        <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Stat label="Calls · 30 days" value={perf.data.calls} />
          <Stat label="Connect rate" value={pct(perf.data.connect_rate)} />
          <Stat label="Conversion" value={pct(perf.data.conversion)} hint="interested or booked, of connected" />
          <Stat label="Leads" value={perf.data.leads} hint={perf.data.avg_call_seconds ? `avg call ${perf.data.avg_call_seconds}s` : undefined} />
        </div>
      )}
      <h2 id="templates" className="mb-3 mt-8 text-lg font-semibold">Templates</h2>
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {GALLERY.map((g) => (
          <button key={g.title} disabled={!can("agents:write")} onClick={() => pick(g.prompt, g.channel)} className="card text-left transition hover:border-brand-300 hover:shadow-md disabled:opacity-60">
            <span className="inline-flex rounded-lg bg-brand-50 p-2 text-brand-600"><Icon name={g.icon} /></span>
            <div className="mt-3 font-semibold">{g.title}</div>
            <div className="mt-1 text-sm text-muted">{g.body}</div>
          </button>
        ))}
      </div>
      <h2 className="mb-3 mt-8 font-semibold">Recent conversations</h2>
      {calls.isLoading ? <Loading /> : calls.data?.items.length ? (
        <Table head={["When", "Direction", "Status", "Outcome", "Duration"]}>
          {calls.data.items.map((c) => (
            <tr key={c.id} className="hover:bg-panel">
              <td className="td"><Link className="text-brand-700 hover:underline" href={`/calling-agent/calls/${c.id}`}>{fmtDate(c.created_at)}</Link> {c.is_mock && <Badge tone="orange">test</Badge>}</td>
              <td className="td capitalize">{c.direction}</td>
              <td className="td"><Badge>{c.status}</Badge></td>
              <td className="td">{c.outcome ? <Badge>{c.outcome}</Badge> : "—"}</td>
              <td className="td">{c.duration_seconds}s</td>
            </tr>
          ))}
        </Table>
      ) : <p className="text-sm text-muted">No conversations yet. Describe a job above to hire your first AI employee.</p>}
    </div>
  );
}

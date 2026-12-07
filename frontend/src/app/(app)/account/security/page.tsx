"use client";

import Link from "next/link";
import { useState } from "react";

import { Badge, ErrorBox, Field, Loading, PageHeader } from "@/components/ui";
import { useApi } from "@/hooks/useApi";
import { api } from "@/lib/api";

type Status = { enabled: boolean; enabled_at: string | null; recovery_codes_left: number; required: boolean };
type Setup = { secret: string; otpauth_uri: string };

export default function SecurityPage() {
  const status = useApi<Status>("/auth/mfa");
  const [setup, setSetup] = useState<Setup | null>(null);
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [codes, setCodes] = useState<string[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const run = async (fn: () => Promise<void>) => {
    setError(null);
    setBusy(true);
    try {
      await fn();
      setCode("");
      setPassword("");
      status.refetch();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  if (!status.data) return status.error ? <ErrorBox error={status.error} /> : <Loading />;
  const s = status.data;

  return (
    <div className="max-w-2xl space-y-6">
      <PageHeader title="Security" subtitle="Protect your sign-in with a code from an authenticator app (Google Authenticator, Microsoft Authenticator, Authy…)." />
      <ErrorBox error={error} />
      {s.required && !s.enabled && (
        <div className="rounded-lg bg-amber-50 px-4 py-3 text-sm text-amber-800">Super Admin needs two-factor login. Turn it on below to open the Super Admin pages.</div>
      )}

      {codes && (
        <section className="card space-y-3">
          <h2 className="font-semibold">Save your recovery codes</h2>
          <p className="text-sm text-muted">Each code works once if you lose your phone. They won&apos;t be shown again: store them somewhere safe, such as a password manager.</p>
          <pre className="grid grid-cols-2 gap-2 rounded-lg bg-panel p-4 font-mono text-sm">{codes.map((c) => <span key={c}>{c}</span>)}</pre>
          <div className="flex gap-2">
            <button className="btn-secondary" onClick={() => navigator.clipboard?.writeText(codes.join("\n"))}>Copy codes</button>
            <button className="btn-primary" onClick={() => setCodes(null)}>I&apos;ve saved them</button>
          </div>
        </section>
      )}

      <section className="card space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="font-semibold">Two-factor login</h2>
          {s.enabled ? <Badge tone="green">on</Badge> : <Badge tone="grey">off</Badge>}
        </div>

        {s.enabled ? (
          <>
            <p className="text-sm text-muted">On since {s.enabled_at ? new Date(s.enabled_at).toLocaleDateString() : "—"}. Recovery codes left: {s.recovery_codes_left}.</p>
            <Field label="Code from your authenticator app"><input className="input" inputMode="numeric" value={code} onChange={(e) => setCode(e.target.value)} placeholder="123456" /></Field>
            <div className="flex flex-wrap gap-2">
              <button className="btn-secondary" disabled={busy || code.trim().length < 6} onClick={() => run(async () => setCodes((await api<{ recovery_codes: string[] }>("/auth/mfa/recovery-codes", { method: "POST", body: { code: code.trim() } })).recovery_codes))}>New recovery codes</button>
            </div>
            {!s.required && (
              <div className="space-y-3 border-t border-line pt-4">
                <h3 className="text-sm font-medium">Turn off two-factor login</h3>
                <Field label="Password"><input className="input" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} /></Field>
                <button className="btn-danger" disabled={busy || !password || code.trim().length < 6} onClick={() => run(async () => { await api("/auth/mfa/disable", { method: "POST", body: { password, code: code.trim() } }); })}>Turn off</button>
                <p className="text-xs text-muted">Uses the password above and the code entered further up.</p>
              </div>
            )}
          </>
        ) : setup ? (
          <>
            <ol className="list-decimal space-y-2 pl-5 text-sm">
              <li>In your authenticator app, choose <strong>Add account → Enter a setup key</strong> (or open the link below on your phone).</li>
              <li>Account: your email · Key: <code className="rounded bg-panel px-2 py-1 font-mono">{setup.secret.replace(/(.{4})/g, "$1 ").trim()}</code> · Type: time-based.</li>
              <li>Enter the 6-digit code the app shows.</li>
            </ol>
            <p className="text-xs"><a className="text-brand-700 underline" href={setup.otpauth_uri}>Open in authenticator app</a></p>
            <Field label="6-digit code"><input className="input tracking-widest" inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value)} placeholder="123456" /></Field>
            <div className="flex gap-2">
              <button className="btn-primary" disabled={busy || code.trim().length < 6} onClick={() => run(async () => { const r = await api<{ recovery_codes: string[] }>("/auth/mfa/enable", { method: "POST", body: { code: code.trim() } }); setSetup(null); setCodes(r.recovery_codes); })}>Turn on</button>
              <button className="btn-secondary" onClick={() => { setSetup(null); setCode(""); }}>Cancel</button>
            </div>
          </>
        ) : (
          <>
            <p className="text-sm text-muted">After your password, Kokila will also ask for a 6-digit code from your phone. Someone who learns your password still can&apos;t sign in.</p>
            <button className="btn-primary" disabled={busy} onClick={() => run(async () => setSetup(await api<Setup>("/auth/mfa/setup", { method: "POST" })))}>Set up two-factor login</button>
          </>
        )}
      </section>

      <section className="card space-y-2">
        <h2 className="font-semibold">Password</h2>
        <p className="text-sm text-muted">To change your password, sign out and use <Link className="text-brand-700 underline" href="/forgot-password">Forgot password</Link>. Changing it signs you out on every device.</p>
      </section>
    </div>
  );
}

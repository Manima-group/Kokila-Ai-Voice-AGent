"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";

import AuthFrame from "@/components/AuthFrame";
import { ErrorBox, Field } from "@/components/ui";
import { api } from "@/lib/api";

function ResetForm() {
  const token = useSearchParams().get("token") ?? "";
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const weak = password.length > 0 && (password.length < 10 || !/[A-Za-z]/.test(password) || !/\d/.test(password));
  const mismatch = confirm.length > 0 && confirm !== password;

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      await api("/auth/password/reset", { method: "POST", body: { token, password } });
      setDone(true);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  if (!token) return <p className="text-sm">This link is incomplete. <Link className="text-brand-700 hover:underline" href="/forgot-password">Ask for a new one</Link>.</p>;
  if (done) return <p className="text-sm">Your password has been changed and you&apos;ve been signed out everywhere. <Link className="text-brand-700 hover:underline" href="/login">Sign in</Link>.</p>;
  return (
    <form onSubmit={submit} className="space-y-4" noValidate>
      <ErrorBox error={error} />
      <Field label="New password" error={weak ? "At least 10 characters, with letters and digits" : undefined}>
        <input className="input" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} />
      </Field>
      <Field label="Confirm new password" error={mismatch ? "Passwords don't match" : undefined}>
        <input className="input" type="password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} />
      </Field>
      <button className="btn-primary w-full" disabled={busy || weak || mismatch || !password || !confirm}>{busy ? "Saving…" : "Set new password"}</button>
    </form>
  );
}

export default function ResetPasswordPage() {
  return (
    <AuthFrame title="Choose a new password" footer={<Link className="text-brand-700 hover:underline" href="/login">Back to sign in</Link>}>
      <Suspense>
        <ResetForm />
      </Suspense>
    </AuthFrame>
  );
}

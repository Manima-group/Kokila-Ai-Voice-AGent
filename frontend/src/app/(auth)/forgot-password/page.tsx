"use client";

import Link from "next/link";
import { useState } from "react";

import AuthFrame from "@/components/AuthFrame";
import { ErrorBox, Field } from "@/components/ui";
import { api } from "@/lib/api";

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      await api("/auth/password/forgot", { method: "POST", body: { email: email.trim() } });
      setSent(true);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <AuthFrame title="Reset your password" footer={<Link className="text-brand-700 hover:underline" href="/login">Back to sign in</Link>}>
      {sent ? (
        <p className="text-sm">If an account exists for <strong>{email.trim()}</strong>, we&apos;ve sent a link to reset the password. It works for 30 minutes.</p>
      ) : (
        <form onSubmit={submit} className="space-y-4" noValidate>
          <ErrorBox error={error} />
          <Field label="Email">
            <input className="input" type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} />
          </Field>
          <button className="btn-primary w-full" disabled={busy || email.trim().length < 3}>{busy ? "Sending…" : "Send reset link"}</button>
        </form>
      )}
    </AuthFrame>
  );
}

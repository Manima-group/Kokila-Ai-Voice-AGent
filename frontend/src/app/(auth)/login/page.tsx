"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import AuthFrame from "@/components/AuthFrame";
import { ErrorBox, Field } from "@/components/ui";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";

const schema = z.object({ email: z.email("Enter a valid email"), password: z.string().min(1, "Password is required") });
type Form = z.infer<typeof schema>;

function LoginForm() {
  const { login } = useAuth();
  const router = useRouter();
  const params = useSearchParams();
  const [error, setError] = useState<unknown>(null);
  const { register, handleSubmit, formState } = useForm<Form>({ resolver: zodResolver(schema) });
  const [mfaToken, setMfaToken] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [verifying, setVerifying] = useState(false);

  const finish = async (accessToken: string) => {
    await login(accessToken);
    const next = params.get("next");
    router.replace(next && next.startsWith("/") && !next.startsWith("//") ? next : "/overview");
  };

  const onSubmit = handleSubmit(async (v) => {
    setError(null);
    try {
      const r = await api<{ access_token?: string; mfa_required?: boolean; mfa_token?: string }>("/auth/login", { method: "POST", body: v });
      if (r.mfa_required && r.mfa_token) setMfaToken(r.mfa_token);
      else if (r.access_token) await finish(r.access_token);
    } catch (e) {
      setError(e);
    }
  });

  const onVerify = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setVerifying(true);
    try {
      const r = await api<{ access_token: string }>("/auth/mfa/verify", { method: "POST", body: { mfa_token: mfaToken, code: code.trim() } });
      await finish(r.access_token);
    } catch (err) {
      setError(err);
    } finally {
      setVerifying(false);
    }
  };

  if (mfaToken) {
    return (
      <form onSubmit={onVerify} className="space-y-4" noValidate>
        <ErrorBox error={error} />
        <p className="text-sm text-muted">Enter the 6-digit code from your authenticator app, or one of your recovery codes.</p>
        <Field label="Verification code">
          <input className="input tracking-widest" inputMode="numeric" autoComplete="one-time-code" autoFocus value={code} onChange={(e) => setCode(e.target.value)} placeholder="123456" />
        </Field>
        <button className="btn-primary w-full" disabled={verifying || code.trim().length < 6}>{verifying ? "Checking…" : "Verify and sign in"}</button>
        <button type="button" className="btn-secondary w-full" onClick={() => { setMfaToken(null); setCode(""); setError(null); }}>Back</button>
      </form>
    );
  }

  return (
    <form onSubmit={onSubmit} className="space-y-4" noValidate>
      <ErrorBox error={error} />
      <Field label="Email" error={formState.errors.email?.message}>
        <input className="input" type="email" autoComplete="email" {...register("email")} />
      </Field>
      <Field label="Password" error={formState.errors.password?.message}>
        <input className="input" type="password" autoComplete="current-password" {...register("password")} />
      </Field>
      <button className="btn-primary w-full" disabled={formState.isSubmitting}>{formState.isSubmitting ? "Signing in…" : "Sign in"}</button>
      <p className="text-center text-sm"><Link className="text-brand-700 hover:underline" href="/forgot-password">Forgot password?</Link></p>
    </form>
  );
}

export default function LoginPage() {
  return (
    <AuthFrame title="Sign in to Kokila" footer={<>New here? <Link className="text-brand-700 hover:underline" href="/signup">Create an account</Link></>}>
      <Suspense>
        <LoginForm />
      </Suspense>
    </AuthFrame>
  );
}

"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { api } from "@/lib/api";
import { useSession } from "./session";
import { ErrorAlert, errorMessage } from "./ui";

export function AuthForm({ mode }: { mode: "login" | "signup" }) {
  const router = useRouter();
  const { reload } = useSession();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [orgName, setOrgName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const body = mode === "signup" ? { email, password, org_name: orgName || null } : { email, password };
      await api(`/api/v1/auth/${mode}`, { method: "POST", body: JSON.stringify(body) });
      await reload();
      router.push("/dashboard");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="card" style={{ maxWidth: 420, margin: "24px auto" }}>
      <h1>{mode === "signup" ? "Create your account" : "Sign in"}</h1>
      <form onSubmit={submit} className="stack" noValidate>
        <div className="field">
          <label htmlFor="email">Email</label>
          <input id="email" type="email" autoComplete="email" required value={email}
            onChange={(e) => setEmail(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="password">Password</label>
          <input id="password" type="password" required minLength={mode === "signup" ? 10 : undefined}
            autoComplete={mode === "signup" ? "new-password" : "current-password"} value={password}
            onChange={(e) => setPassword(e.target.value)} />
          {mode === "signup" ? <div className="hint">At least 10 characters.</div> : null}
        </div>
        {mode === "signup" ? (
          <div className="field">
            <label htmlFor="org">Workspace name (optional)</label>
            <input id="org" type="text" value={orgName} onChange={(e) => setOrgName(e.target.value)} />
          </div>
        ) : null}
        <ErrorAlert error={error} />
        <button type="submit" className="btn btn-primary" disabled={busy}>
          {busy ? "Please wait…" : mode === "signup" ? "Create account" : "Sign in"}
        </button>
        <p className="muted small">
          {mode === "signup" ? (
            <>Already have an account? <Link href="/login">Sign in</Link></>
          ) : (
            <>New here? <Link href="/signup">Create an account</Link></>
          )}
        </p>
      </form>
    </div>
  );
}

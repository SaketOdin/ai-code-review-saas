"use client";

import { useEffect, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { percent } from "@/lib/format";
import { useSession } from "./session";

export function SeverityBadge({ severity }: { severity: string }) {
  return <span className={`badge sev-${severity}`}>{severity}</span>;
}

export function StatusBadge({ status }: { status: string }) {
  return <span className={`badge status-${status}`}>{status}</span>;
}

export function Meter({ used, limit, label }: { used: number; limit: number; label: string }) {
  const p = percent(used, limit);
  const cls = p >= 100 ? "meter full" : p >= 80 ? "meter warn" : "meter";
  return (
    <div>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <span>{label}</span>
        <span className="muted small">
          {used} / {limit}
        </span>
      </div>
      <div
        className={cls}
        role="progressbar"
        aria-label={label}
        aria-valuenow={used}
        aria-valuemin={0}
        aria-valuemax={limit}
      >
        <span style={{ width: `${p}%` }} />
      </div>
    </div>
  );
}

export function ErrorAlert({ error }: { error: string | null }) {
  if (!error) return null;
  return (
    <div className="alert alert-error" role="alert">
      {error}
    </div>
  );
}

/** Client-side guard for app pages: redirects to /login when there is no session. */
export function RequireAuth({ children }: { children: ReactNode }) {
  const { me, loading } = useSession();
  const router = useRouter();
  useEffect(() => {
    if (!loading && !me) router.replace("/login");
  }, [loading, me, router]);
  if (loading || !me) return <p className="muted">Loading…</p>;
  return <>{children}</>;
}

export function errorMessage(e: unknown): string {
  return e instanceof Error ? e.message : "Something went wrong";
}

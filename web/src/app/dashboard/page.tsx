"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { ReviewTable } from "@/components/review-table";
import { ErrorAlert, Meter, RequireAuth, SeverityBadge, errorMessage } from "@/components/ui";
import { api } from "@/lib/api";
import { SEVERITIES } from "@/lib/format";
import type { ReviewSummary, Stats, Usage } from "@/lib/types";

function Dashboard() {
  const [usage, setUsage] = useState<Usage | null>(null);
  const [stats, setStats] = useState<Stats | null>(null);
  const [recent, setRecent] = useState<ReviewSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    Promise.all([
      api<Usage>("/api/v1/usage"),
      api<Stats>("/api/v1/dashboard/stats"),
      api<{ items: ReviewSummary[] }>("/api/v1/reviews?limit=5"),
    ])
      .then(([u, s, r]) => {
        setUsage(u);
        setStats(s);
        setRecent(r.items);
      })
      .catch((e) => setError(errorMessage(e)));
  }, []);

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Dashboard</h1>
          <p className="muted">Usage against your plan, finding trends and recent reviews.</p>
        </div>
        <Link href="/reviews/new" className="btn btn-primary">
          New review
        </Link>
      </div>
      <ErrorAlert error={error} />
      <div className="grid grid-2">
        <section className="card stack" aria-labelledby="usage-h">
          <div className="row" style={{ justifyContent: "space-between" }}>
            <h2 id="usage-h">Usage this period</h2>
            {usage ? <span className="badge">{usage.plan.name} plan</span> : null}
          </div>
          {usage ? (
            <>
              <Meter label="Reviews" used={usage.reviews.used} limit={usage.reviews.limit} />
              <Meter label="Follow-up questions" used={usage.followups.used} limit={usage.followups.limit} />
              <p className="muted small">
                Resets {new Date(usage.resets_at).toLocaleDateString()}.{" "}
                <Link href="/billing">Manage plan</Link>
              </p>
            </>
          ) : (
            <p className="muted">Loading…</p>
          )}
        </section>
        <section className="card" aria-labelledby="sev-h">
          <h2 id="sev-h">Findings by severity</h2>
          <p className="muted small">Last {stats?.window_days ?? 30} days</p>
          {stats ? (
            <table>
              <tbody>
                {SEVERITIES.map((s) => (
                  <tr key={s}>
                    <td>
                      <SeverityBadge severity={s} />
                    </td>
                    <td style={{ textAlign: "right" }} className="stat">
                      {stats.findings_by_severity[s] ?? 0}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <p className="muted">Loading…</p>
          )}
        </section>
      </div>
      <section className="card" style={{ marginTop: 16 }} aria-labelledby="recent-h">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h2 id="recent-h">Recent reviews</h2>
          <Link href="/reviews">View all</Link>
        </div>
        {recent && recent.length === 0 ? (
          <div className="empty">
            No reviews yet. <Link href="/reviews/new">Run your first review</Link>.
          </div>
        ) : (
          <ReviewTable items={recent ?? []} />
        )}
      </section>
    </div>
  );
}

export default function DashboardPage() {
  return (
    <RequireAuth>
      <Dashboard />
    </RequireAuth>
  );
}

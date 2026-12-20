"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { Plan } from "@/lib/types";

export function PlanGrid({
  currentPlan,
  onChoose,
  busy,
}: {
  currentPlan?: string;
  onChoose?: (planId: string) => void;
  busy?: string | null;
}) {
  const [plans, setPlans] = useState<Plan[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api<Plan[]>("/api/v1/billing/plans")
      .then(setPlans)
      .catch(() => setError("Plans are unavailable while the API is offline."));
  }, []);
  if (error) return <p className="muted">{error}</p>;
  if (!plans) return <p className="muted">Loading plans…</p>;
  return (
    <div className="grid grid-3">
      {plans.map((p) => (
        <div key={p.id} className={`card plan-card${p.id === currentPlan ? " current" : ""}`}>
          <h3>{p.name}</h3>
          <div className="price">
            ${p.monthly_price_usd}
            <span className="muted small"> / month</span>
          </div>
          <ul className="clean small">
            <li>{p.reviews_per_month} reviews / month</li>
            <li>{p.followups_per_month} follow-up questions / month</li>
            <li>Diffs up to {p.max_diff_kb} KB</li>
            <li>
              {p.max_seats} seat{p.max_seats > 1 ? "s" : ""}
            </li>
            {p.features.map((f) => (
              <li key={f}>{f}</li>
            ))}
          </ul>
          {onChoose ? (
            <div style={{ marginTop: 12 }}>
              {p.id === currentPlan ? (
                <span className="badge status-completed">Current plan</span>
              ) : p.id === "free" ? null : (
                <button className="btn btn-primary" disabled={!!busy} onClick={() => onChoose(p.id)}>
                  {busy === p.id ? "Redirecting…" : `Upgrade to ${p.name}`}
                </button>
              )}
            </div>
          ) : null}
        </div>
      ))}
    </div>
  );
}

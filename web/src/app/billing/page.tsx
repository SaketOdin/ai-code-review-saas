"use client";

import { useEffect, useState } from "react";
import { PlanGrid } from "@/components/plan-grid";
import { useSession } from "@/components/session";
import { ErrorAlert, Meter, RequireAuth, errorMessage } from "@/components/ui";
import { api } from "@/lib/api";
import type { Usage } from "@/lib/types";

function Billing() {
  const { me, meta } = useSession();
  const [usage, setUsage] = useState<Usage | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const canManage = me?.role === "owner" || me?.role === "admin";

  useEffect(() => {
    api<Usage>("/api/v1/usage").then(setUsage).catch((e) => setError(errorMessage(e)));
  }, []);

  async function choose(plan: string) {
    setBusy(plan);
    setError(null);
    try {
      const { url } = await api<{ url: string }>("/api/v1/billing/checkout", {
        method: "POST",
        body: JSON.stringify({ plan }),
      });
      window.location.assign(url);
    } catch (e) {
      setError(errorMessage(e));
      setBusy(null);
    }
  }

  return (
    <div>
      <h1>Billing</h1>
      <p className="muted">
        {meta?.billing_provider === "stripe"
          ? "Checkout runs on Stripe in test mode: use Stripe's published test cards, no real charges."
          : "Demo billing: checkout is simulated locally and confirmed through the same signed-webhook path Stripe uses."}
      </p>
      <ErrorAlert error={error} />
      {usage ? (
        <div className="card stack" style={{ marginBottom: 16 }}>
          <div className="row" style={{ justifyContent: "space-between" }}>
            <h2>
              Current plan: {usage.plan.name}
            </h2>
            <span className="muted small">Period {usage.period}</span>
          </div>
          <Meter label="Reviews" used={usage.reviews.used} limit={usage.reviews.limit} />
          <Meter label="Follow-up questions" used={usage.followups.used} limit={usage.followups.limit} />
        </div>
      ) : null}
      {!canManage ? <p className="muted">Only workspace owners and admins can change the plan.</p> : null}
      <PlanGrid currentPlan={usage?.plan.id} onChoose={canManage ? choose : undefined} busy={busy} />
    </div>
  );
}

export default function BillingPage() {
  return (
    <RequireAuth>
      <Billing />
    </RequireAuth>
  );
}

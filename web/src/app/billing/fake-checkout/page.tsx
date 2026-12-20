"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { ErrorAlert, RequireAuth, errorMessage } from "@/components/ui";
import { api } from "@/lib/api";

/** Demo-mode stand-in for a hosted checkout page. No payment details are collected. */
function FakeCheckout() {
  const params = useSearchParams();
  const router = useRouter();
  const sessionId = params.get("session_id") ?? "";
  const plan = params.get("plan") ?? "";
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      await api("/api/v1/billing/fake/complete", { method: "POST", body: JSON.stringify({ session_id: sessionId }) });
      router.push("/billing?upgraded=1");
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  }

  return (
    <div className="card stack" style={{ maxWidth: 520, margin: "24px auto" }}>
      <h1>Demo checkout</h1>
      <p>
        You are upgrading to the <strong>{plan || "selected"}</strong> plan. This page simulates a payment
        provider&apos;s hosted checkout. Confirming sends a signed <code>checkout.session.completed</code> event through
        the real webhook handler.
      </p>
      <p className="muted small">No card details are collected and nothing is charged.</p>
      <ErrorAlert error={error} />
      <div className="row">
        <button className="btn btn-primary" onClick={confirm} disabled={busy || !sessionId}>
          {busy ? "Confirming…" : "Confirm test upgrade"}
        </button>
        <Link href="/billing" className="btn">
          Cancel
        </Link>
      </div>
    </div>
  );
}

export default function FakeCheckoutPage() {
  return (
    <RequireAuth>
      <Suspense fallback={<p className="muted">Loading…</p>}>
        <FakeCheckout />
      </Suspense>
    </RequireAuth>
  );
}

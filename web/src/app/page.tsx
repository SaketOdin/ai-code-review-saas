import Link from "next/link";
import { PlanGrid } from "@/components/plan-grid";

const STEPS = [
  { title: "Bring a change", body: "Paste a unified diff, upload a .patch file, or point at a public GitHub pull request." },
  {
    title: "Watch the review stream",
    body: "The AI agent reads the diff, checks your project's review rules, and streams findings as it goes.",
  },
  {
    title: "Triage by severity",
    body: "Every finding is tied to a file and line, ranked critical to info, with a concrete fix. Ask follow-ups.",
  },
];

export default function Home() {
  return (
    <div className="stack">
      <section className="hero">
        <h1>Severity-ranked AI code review, streamed line by line.</h1>
        <p>
          Paste a diff or a GitHub PR URL. Get findings tied to the exact file and line, compare them with similar
          past findings, and track usage against your plan.
        </p>
        <div className="row">
          <Link href="/signup" className="btn btn-primary">
            Start free
          </Link>
          <Link href="/login" className="btn">
            Sign in
          </Link>
        </div>
      </section>
      <section className="grid grid-3">
        {STEPS.map((s, i) => (
          <div className="card" key={s.title}>
            <div className="muted small">Step {i + 1}</div>
            <h3>{s.title}</h3>
            <p className="muted">{s.body}</p>
          </div>
        ))}
      </section>
      <section>
        <h2 style={{ marginTop: 28 }}>Pricing</h2>
        <p className="muted small">Billing runs in Stripe test mode (or a fake provider in demo mode); no real charges.</p>
        <PlanGrid />
      </section>
    </div>
  );
}

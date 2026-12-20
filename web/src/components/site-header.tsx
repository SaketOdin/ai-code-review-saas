"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useSession } from "./session";

const APP_LINKS = [
  { href: "/dashboard", label: "Dashboard" },
  { href: "/reviews/new", label: "New review" },
  { href: "/reviews", label: "History" },
  { href: "/projects", label: "Projects" },
  { href: "/billing", label: "Billing" },
  { href: "/team", label: "Team" },
];

export function SiteHeader() {
  const { me, meta, logout } = useSession();
  const pathname = usePathname();
  const router = useRouter();
  return (
    <header className="header">
      <div className="container">
        <Link href={me ? "/dashboard" : "/"} className="brand">
          <span className="brand-mark" aria-hidden /> CodeReview AI
        </Link>
        {me ? (
          <nav className="nav" aria-label="Main">
            {APP_LINKS.map((l) => (
              <Link key={l.href} href={l.href} aria-current={pathname === l.href ? "page" : undefined}>
                {l.label}
              </Link>
            ))}
          </nav>
        ) : null}
        <span className="spacer" />
        {meta?.demo_mode ? (
          <span className="badge status-running" title="Fake LLM and fake billing; no API keys or payments">
            Demo mode
          </span>
        ) : null}
        {me ? (
          <div className="row">
            <span className="muted small">{me.user.email}</span>
            <button
              className="btn btn-sm"
              onClick={async () => {
                await logout();
                router.push("/login");
              }}
            >
              Sign out
            </button>
          </div>
        ) : (
          <div className="row">
            <Link href="/login" className="btn btn-sm">
              Sign in
            </Link>
            <Link href="/signup" className="btn btn-sm btn-primary">
              Get started
            </Link>
          </div>
        )}
      </div>
    </header>
  );
}

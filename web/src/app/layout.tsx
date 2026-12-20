import type { Metadata, Viewport } from "next";
import { SessionProvider } from "@/components/session";
import { SiteHeader } from "@/components/site-header";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: "CodeReview AI", template: "%s · CodeReview AI" },
  description:
    "AI code review SaaS: paste a diff or a GitHub PR and get a streaming, severity-ranked review tied to file and line.",
  robots: { index: false, follow: false },
};

export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#ffffff" },
    { media: "(prefers-color-scheme: dark)", color: "#0d0f14" },
  ],
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en">
      <body>
        <a href="#main" className="skip-link">
          Skip to content
        </a>
        <SessionProvider>
          <SiteHeader />
          <main id="main" tabIndex={-1}>
            <div className="container">{children}</div>
          </main>
        </SessionProvider>
        <footer className="footer">
          <div className="container row" style={{ justifyContent: "space-between" }}>
            <span>CodeReview AI · portfolio project · MIT licensed</span>
            <span>Built with AI assistance (Claude)</span>
          </div>
        </footer>
      </body>
    </html>
  );
}

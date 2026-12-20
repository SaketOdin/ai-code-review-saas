"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { ErrorAlert, RequireAuth, errorMessage } from "@/components/ui";
import { api, apiRaw } from "@/lib/api";
import { SAMPLE_DIFF } from "@/lib/samples";
import type { Project, ReviewSummary } from "@/lib/types";

type Source = "paste" | "upload" | "github";

function NewReview() {
  const router = useRouter();
  const [source, setSource] = useState<Source>("paste");
  const [title, setTitle] = useState("");
  const [diff, setDiff] = useState("");
  const [prUrl, setPrUrl] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [projectId, setProjectId] = useState("");
  const [projects, setProjects] = useState<Project[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<Project[]>("/api/v1/projects").then(setProjects).catch(() => setProjects([]));
  }, []);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      let review: ReviewSummary;
      if (source === "upload") {
        if (!file) throw new Error("Choose a .diff or .patch file");
        const form = new FormData();
        form.set("file", file);
        form.set("title", title);
        if (projectId) form.set("project_id", projectId);
        review = await (await apiRaw("/api/v1/reviews/upload", { method: "POST", body: form })).json();
      } else {
        review = await api<ReviewSummary>("/api/v1/reviews", {
          method: "POST",
          body: JSON.stringify({
            title,
            source,
            diff: source === "paste" ? diff : null,
            pr_url: source === "github" ? prUrl : null,
            project_id: projectId || null,
          }),
        });
      }
      router.push(`/reviews/${review.id}`);
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  }

  return (
    <div style={{ maxWidth: 860 }}>
      <h1>New review</h1>
      <p className="muted">Each review uses one unit of your monthly quota. Failed reviews are refunded.</p>
      <form className="card stack" onSubmit={submit}>
        <div className="tabs" role="tablist" aria-label="Input source">
          {(["paste", "upload", "github"] as Source[]).map((s) => (
            <button key={s} type="button" role="tab" aria-selected={source === s} onClick={() => setSource(s)}>
              {s === "paste" ? "Paste diff" : s === "upload" ? "Upload patch" : "GitHub PR"}
            </button>
          ))}
        </div>
        <div className="field">
          <label htmlFor="title">Title</label>
          <input id="title" type="text" placeholder="e.g. Add order search endpoint" value={title}
            onChange={(e) => setTitle(e.target.value)} />
        </div>
        {source === "paste" ? (
          <div className="field">
            <div className="row" style={{ justifyContent: "space-between" }}>
              <label htmlFor="diff">Unified diff</label>
              <button type="button" className="btn btn-sm" onClick={() => setDiff(SAMPLE_DIFF)}>
                Insert sample diff
              </button>
            </div>
            <textarea id="diff" className="mono" placeholder="Paste the output of git diff" value={diff}
              onChange={(e) => setDiff(e.target.value)} />
          </div>
        ) : null}
        {source === "upload" ? (
          <div className="field">
            <label htmlFor="file">Patch file</label>
            <input id="file" type="file" accept=".diff,.patch,text/plain"
              onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
            <div className="hint">Output of git diff or git format-patch, UTF-8.</div>
          </div>
        ) : null}
        {source === "github" ? (
          <div className="field">
            <label htmlFor="pr">Public pull request URL</label>
            <input id="pr" type="url" placeholder="https://github.com/owner/repo/pull/123" value={prUrl}
              onChange={(e) => setPrUrl(e.target.value)} />
            <div className="hint">Only public repositories; the diff is fetched server-side from github.com.</div>
          </div>
        ) : null}
        <div className="field">
          <label htmlFor="project">Project (applies its review rules)</label>
          <select id="project" value={projectId} onChange={(e) => setProjectId(e.target.value)}>
            <option value="">No project</option>
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name} ({p.rules.length} rules)
              </option>
            ))}
          </select>
        </div>
        <ErrorAlert error={error} />
        <div>
          <button type="submit" className="btn btn-primary" disabled={busy}>
            {busy ? "Starting…" : "Run review"}
          </button>
        </div>
      </form>
    </div>
  );
}

export default function NewReviewPage() {
  return (
    <RequireAuth>
      <NewReview />
    </RequireAuth>
  );
}

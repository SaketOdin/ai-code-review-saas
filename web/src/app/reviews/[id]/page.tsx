"use client";

import { use, useEffect, useMemo, useReducer, useState } from "react";
import { DiffView } from "@/components/diff-view";
import { FindingCard } from "@/components/finding-card";
import { ErrorAlert, RequireAuth, SeverityBadge, StatusBadge, errorMessage } from "@/components/ui";
import { anchorId } from "@/lib/diff";
import { api, apiStream } from "@/lib/api";
import { SEVERITIES, countBySeverity, sortFindings } from "@/lib/format";
import { applyEvent, initialLive, type LiveReview } from "@/lib/review-state";
import type { SseEvent } from "@/lib/sse";
import type { ReviewDetail } from "@/lib/types";

type Action = { type: "reset"; state: LiveReview } | { type: "event"; ev: SseEvent };

function reducer(state: LiveReview, action: Action): LiveReview {
  return action.type === "reset" ? action.state : applyEvent(state, action.ev);
}

function ReviewView({ id }: { id: string }) {
  const [detail, setDetail] = useState<ReviewDetail | null>(null);
  const [live, dispatch] = useReducer(reducer, initialLive());
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<string>("all");

  useEffect(() => {
    const ctrl = new AbortController();
    (async () => {
      try {
        const d = await api<ReviewDetail>(`/api/v1/reviews/${id}`, { signal: ctrl.signal });
        setDetail(d);
        if (d.status === "completed" || d.status === "failed") {
          dispatch({
            type: "reset",
            state: {
              ...initialLive(d.status),
              narrative: d.summary,
              findings: d.findings_list,
              error: d.error,
              done: { model: d.model, stop_reason: d.stop_reason, input_tokens: d.input_tokens,
                output_tokens: d.output_tokens },
            },
          });
          return;
        }
        await apiStream(`/api/v1/reviews/${id}/events`, { signal: ctrl.signal }, (ev) => dispatch({ type: "event", ev }));
      } catch (e) {
        if (!ctrl.signal.aborted) setError(errorMessage(e));
      }
    })();
    return () => ctrl.abort();
  }, [id]);

  const sorted = useMemo(() => sortFindings(live.findings), [live.findings]);
  const shown = filter === "all" ? sorted : sorted.filter((f) => f.severity === filter);
  const counts = countBySeverity(live.findings);
  const highlight = useMemo(() => new Set(live.findings.map((f) => anchorId(f.file, f.line))), [live.findings]);
  const running = live.status === "pending" || live.status === "running";

  function jump(anchor: string) {
    document.getElementById(anchor)?.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  if (error && !detail) return <ErrorAlert error={error} />;
  if (!detail) return <p className="muted">Loading review…</p>;

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>{detail.title}</h1>
          <div className="row small muted">
            <StatusBadge status={live.status} />
            <span>{detail.files_changed} file(s)</span>
            <span>{detail.source}{detail.source_ref ? `: ${detail.source_ref}` : ""}</span>
            {live.done?.model ? <span>model: {live.done.model}</span> : null}
            {live.done?.input_tokens ? (
              <span>
                tokens: {live.done.input_tokens} in / {live.done.output_tokens} out
              </span>
            ) : null}
          </div>
        </div>
      </div>
      <ErrorAlert error={error ?? live.error} />
      {live.done?.truncated ? (
        <div className="alert alert-warn" role="status">
          The model hit its output limit; the review may be incomplete.
        </div>
      ) : null}
      <div className="grid grid-2" style={{ alignItems: "start", marginTop: 12 }}>
        <section className="stack" aria-labelledby="findings-h">
          <div className="card">
            <h2 id="findings-h">
              Findings <span className="muted">({live.findings.length})</span>
            </h2>
            <div className="row small" role="group" aria-label="Filter by severity">
              <button className="btn btn-sm" aria-pressed={filter === "all"} onClick={() => setFilter("all")}>
                All
              </button>
              {SEVERITIES.filter((s) => counts[s] > 0).map((s) => (
                <button key={s} className="btn btn-sm" aria-pressed={filter === s} onClick={() => setFilter(s)}>
                  <SeverityBadge severity={s} /> {counts[s]}
                </button>
              ))}
            </div>
          </div>
          <div aria-live="polite">
            {shown.map((f) => (
              <FindingCard key={f.id} finding={f} onJump={jump} />
            ))}
            {!running && live.findings.length === 0 && live.status === "completed" ? (
              <div className="card empty">No issues found in this diff.</div>
            ) : null}
          </div>
          <div className="card">
            <h3>Reviewer notes</h3>
            <div className={`narrative${running ? " cursor" : ""}`} aria-live="polite">
              {live.narrative || (running ? "Starting review…" : "")}
            </div>
            {live.tools.length > 0 ? (
              <details style={{ marginTop: 8 }}>
                <summary className="small muted">Agent tool calls ({live.tools.length})</summary>
                <div className="tool-log">
                  {live.tools.map((t, i) => (
                    <div key={i}>
                      {t.name}: {t.summary}
                    </div>
                  ))}
                </div>
              </details>
            ) : null}
          </div>
        </section>
        <section aria-label="Diff">
          <DiffView diff={detail.diff} highlight={highlight} />
        </section>
      </div>
    </div>
  );
}

export default function ReviewPage({ params }: PageProps<"/reviews/[id]">) {
  const { id } = use(params);
  return (
    <RequireAuth>
      <ReviewView id={id} />
    </RequireAuth>
  );
}

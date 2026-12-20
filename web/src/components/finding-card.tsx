"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";
import { anchorId } from "@/lib/diff";
import { apiStream, api } from "@/lib/api";
import { location } from "@/lib/format";
import type { Finding } from "@/lib/types";
import { ErrorAlert, SeverityBadge, errorMessage } from "./ui";

interface FollowUp {
  id: string;
  question: string;
  answer: string;
}

export function FindingCard({ finding, onJump }: { finding: Finding; onJump: (anchor: string) => void }) {
  const [open, setOpen] = useState(false);
  const [history, setHistory] = useState<FollowUp[] | null>(null);
  const [question, setQuestion] = useState("");
  const [streaming, setStreaming] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const base = `/api/v1/reviews/${finding.review_id}/findings/${finding.id}`;

  async function toggle() {
    const next = !open;
    setOpen(next);
    if (next && history === null) {
      try {
        setHistory(await api<FollowUp[]>(`${base}/followups`));
      } catch (e) {
        setError(errorMessage(e));
        setHistory([]);
      }
    }
  }

  async function ask(e: FormEvent) {
    e.preventDefault();
    const q = question.trim();
    if (!q) return;
    setError(null);
    setStreaming("");
    let answer = "";
    let failed: string | null = null;
    try {
      await apiStream(`${base}/ask`, { method: "POST", body: JSON.stringify({ question: q }) }, (ev) => {
        const d = ev.data as Record<string, unknown>;
        if (ev.event === "token") {
          answer += String(d.text ?? "");
          setStreaming(answer);
        } else if (ev.event === "error") failed = String(d.message ?? "follow-up failed");
        else if (ev.event === "done") setHistory((h) => [...(h ?? []), { id: String(d.id), question: q, answer }]);
      });
      if (failed) setError(failed);
      else setQuestion("");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setStreaming(null);
    }
  }

  return (
    <article className={`finding finding-${finding.severity}`} aria-label={`${finding.severity} finding: ${finding.title}`}>
      <div className="row small">
        <SeverityBadge severity={finding.severity} />
        <span className="badge">{finding.category}</span>
        <button className="btn btn-sm" type="button" onClick={() => onJump(anchorId(finding.file, finding.line))}
          title="Show in diff">
          <code>{location(finding)}</code>
        </button>
        {!finding.line_verified ? (
          <span className="muted" title="The line is not on the new side of a hunk in this diff">
            line not in diff
          </span>
        ) : null}
      </div>
      <h3>{finding.title}</h3>
      <p>{finding.explanation}</p>
      {finding.suggestion ? (
        <>
          <div className="small muted">Suggested fix</div>
          <pre>{finding.suggestion}</pre>
        </>
      ) : null}
      {finding.similar.length > 0 ? (
        <div className="small muted" style={{ marginTop: 8 }}>
          Similar past findings:{" "}
          {finding.similar.map((s, i) => (
            <span key={`${s.review_id}-${i}`}>
              {i > 0 ? ", " : ""}
              <Link href={`/reviews/${s.review_id}`}>{s.title}</Link> ({Math.round(s.score * 100)}%)
            </span>
          ))}
        </div>
      ) : null}
      <div style={{ marginTop: 8 }}>
        <button className="btn btn-sm" type="button" onClick={toggle} aria-expanded={open}>
          {open ? "Hide follow-ups" : "Ask a follow-up"}
        </button>
      </div>
      {open ? (
        <div className="stack" style={{ marginTop: 10 }}>
          {(history ?? []).map((h) => (
            <div key={h.id} className="small">
              <strong>Q:</strong> {h.question}
              <div className="narrative">{h.answer}</div>
            </div>
          ))}
          {streaming !== null ? (
            <div className="small">
              <strong>Q:</strong> {question}
              <div className="narrative cursor">{streaming}</div>
            </div>
          ) : null}
          <form className="row" onSubmit={ask}>
            <label htmlFor={`q-${finding.id}`} className="skip-link">
              Follow-up question
            </label>
            <input id={`q-${finding.id}`} type="text" placeholder="e.g. How would I test this fix?" value={question}
              onChange={(e) => setQuestion(e.target.value)} style={{ flex: 1 }} maxLength={2000} />
            <button className="btn btn-primary btn-sm" disabled={streaming !== null || !question.trim()}>
              Ask
            </button>
          </form>
          <ErrorAlert error={error} />
        </div>
      ) : null}
    </article>
  );
}

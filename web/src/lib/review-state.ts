/**
 * Pure reducer for a review's live stream. Kept free of React so it is unit-testable and
 * so the replay-then-live semantics (the backend replays history to late subscribers) are
 * idempotent: a finding seen twice is stored once.
 */
import type { SseEvent } from "./sse";
import type { Finding, ReviewStatus } from "./types";

export interface LiveReview {
  status: ReviewStatus;
  narrative: string;
  tools: { name: string; summary: string }[];
  findings: Finding[];
  error: string | null;
  done: { model?: string | null; stop_reason?: string | null; truncated?: boolean; input_tokens?: number;
    output_tokens?: number } | null;
}

export const initialLive = (status: ReviewStatus = "pending"): LiveReview => ({
  status,
  narrative: "",
  tools: [],
  findings: [],
  error: null,
  done: null,
});

export function applyEvent(state: LiveReview, ev: SseEvent): LiveReview {
  const d = (ev.data ?? {}) as Record<string, unknown>;
  switch (ev.event) {
    case "status":
      return { ...state, status: (d.status as ReviewStatus) ?? state.status };
    case "token":
      return { ...state, narrative: state.narrative + String(d.text ?? "") };
    case "tool":
      return { ...state, tools: [...state.tools, { name: String(d.name ?? ""), summary: String(d.summary ?? "") }] };
    case "finding": {
      const f = d as unknown as Finding;
      if (state.findings.some((x) => x.id === f.id)) return state;
      return { ...state, findings: [...state.findings, f] };
    }
    case "error":
      return { ...state, status: "failed", error: String(d.message ?? "review failed") };
    case "done":
      return { ...state, status: "completed", done: d as LiveReview["done"] };
    default:
      return state;
  }
}

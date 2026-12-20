import { describe, expect, it } from "vitest";
import { anchorId, parseDiffForDisplay } from "@/lib/diff";
import { countBySeverity, percent, relativeTime, sortFindings } from "@/lib/format";
import { applyEvent, initialLive } from "@/lib/review-state";
import { SAMPLE_DIFF } from "@/lib/samples";
import type { Finding } from "@/lib/types";

const finding = (id: string, severity: Finding["severity"], file = "a.py", line = 1): Finding => ({
  id, review_id: "r", file, line, end_line: null, severity, category: "security", title: id, explanation: "",
  suggestion: "", line_verified: true, similar: [],
});

describe("review stream reducer", () => {
  it("accumulates tokens, tools and findings, and dedupes replayed findings", () => {
    let s = initialLive();
    s = applyEvent(s, { event: "status", data: { status: "running" } });
    s = applyEvent(s, { event: "token", data: { text: "Looking " } });
    s = applyEvent(s, { event: "token", data: { text: "closer" } });
    s = applyEvent(s, { event: "tool", data: { name: "get_file_context", summary: "a.py:1" } });
    s = applyEvent(s, { event: "finding", data: finding("f1", "high") });
    s = applyEvent(s, { event: "finding", data: finding("f1", "high") });
    s = applyEvent(s, { event: "done", data: { model: "fake-reviewer", findings: 1 } });
    expect(s.status).toBe("completed");
    expect(s.narrative).toBe("Looking closer");
    expect(s.tools).toHaveLength(1);
    expect(s.findings).toHaveLength(1);
    expect(s.done?.model).toBe("fake-reviewer");
  });

  it("marks failures", () => {
    const s = applyEvent(initialLive("running"), { event: "error", data: { message: "provider down" } });
    expect(s).toMatchObject({ status: "failed", error: "provider down" });
  });
});

describe("format helpers", () => {
  it("sorts by severity, then file, then line", () => {
    const out = sortFindings([finding("a", "low", "b.py", 2), finding("b", "critical", "z.py", 9),
      finding("c", "low", "b.py", 1), finding("d", "high")]);
    expect(out.map((f) => f.id)).toEqual(["b", "d", "c", "a"]);
  });
  it("counts severities and clamps percentages", () => {
    expect(countBySeverity([finding("a", "low"), finding("b", "low")]).low).toBe(2);
    expect(percent(5, 0)).toBe(0);
    expect(percent(30, 20)).toBe(100);
    expect(percent(1, 4)).toBe(25);
  });
  it("renders relative times for naive UTC timestamps", () => {
    const now = new Date("2026-01-01T12:00:00Z");
    expect(relativeTime("2026-01-01T11:59:50", now)).toBe("just now");
    expect(relativeTime("2026-01-01T11:00:00Z", now)).toBe("1 h ago");
    expect(relativeTime("2025-12-30T12:00:00+00:00", now)).toBe("2 d ago");
  });
});

describe("display diff parser", () => {
  it("numbers new-side lines so findings can anchor into the diff", () => {
    const [file] = parseDiffForDisplay(SAMPLE_DIFF);
    expect(file.path).toBe("services/orders.py");
    const sql = file.lines.find((l) => l.text.includes("cur.execute(f\""));
    expect(sql?.kind).toBe("add");
    expect(sql?.newNo).toBe(11);
    const last = file.lines.filter((l) => l.newNo !== null).at(-1);
    expect(last?.newNo).toBe(17);
    expect(anchorId("services/orders.py", 11)).toBe("L-services_orders_py-11");
  });
});

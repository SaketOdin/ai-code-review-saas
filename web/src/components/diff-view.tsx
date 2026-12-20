"use client";

import { useMemo } from "react";
import { anchorId, parseDiffForDisplay } from "@/lib/diff";

export function DiffView({ diff, highlight }: { diff: string; highlight: Set<string> }) {
  const files = useMemo(() => parseDiffForDisplay(diff), [diff]);
  if (files.length === 0) return <p className="muted">No diff content.</p>;
  return (
    <div className="diff" aria-label="Diff">
      {files.map((f) => (
        <div key={f.path}>
          <div className="diff-file">{f.path}</div>
          {f.lines.map((l, i) => {
            const id = l.newNo !== null ? anchorId(f.path, l.newNo) : undefined;
            const hl = id && highlight.has(id) ? " hl" : "";
            return (
              <div key={i} id={id} className={`diff-line ${l.kind}${hl}`}>
                <span className="no">{l.kind === "hunk" ? "" : (l.newNo ?? "")}</span>
                <span>
                  {l.kind === "add" ? "+" : l.kind === "del" ? "-" : l.kind === "ctx" ? " " : ""}
                  {l.text}
                </span>
              </div>
            );
          })}
        </div>
      ))}
    </div>
  );
}

"use client";

import Link from "next/link";
import { relativeTime } from "@/lib/format";
import type { ReviewSummary } from "@/lib/types";
import { StatusBadge } from "./ui";

export function ReviewTable({ items }: { items: ReviewSummary[] }) {
  return (
    <table>
      <thead>
        <tr>
          <th>Title</th>
          <th>Status</th>
          <th>Files</th>
          <th>Findings</th>
          <th>Created</th>
        </tr>
      </thead>
      <tbody>
        {items.map((r) => (
          <tr key={r.id}>
            <td>
              <Link href={`/reviews/${r.id}`}>{r.title}</Link>
              <div className="muted small">{r.source}</div>
            </td>
            <td>
              <StatusBadge status={r.status} />
            </td>
            <td>{r.files_changed}</td>
            <td>{r.findings}</td>
            <td className="muted small">{relativeTime(r.created_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

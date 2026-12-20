"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { ReviewTable } from "@/components/review-table";
import { ErrorAlert, RequireAuth, errorMessage } from "@/components/ui";
import { api } from "@/lib/api";
import type { ReviewSummary } from "@/lib/types";

const PAGE = 20;

function History() {
  const [data, setData] = useState<{ items: ReviewSummary[]; total: number } | null>(null);
  const [offset, setOffset] = useState(0);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api<{ items: ReviewSummary[]; total: number }>(`/api/v1/reviews?limit=${PAGE}&offset=${offset}`)
      .then(setData)
      .catch((e) => setError(errorMessage(e)));
  }, [offset]);

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Review history</h1>
          <p className="muted">{data ? `${data.total} review(s) in this workspace` : "Loading…"}</p>
        </div>
        <Link href="/reviews/new" className="btn btn-primary">
          New review
        </Link>
      </div>
      <ErrorAlert error={error} />
      <div className="card">
        {data && data.items.length === 0 ? <div className="empty">No reviews yet.</div> : null}
        {data && data.items.length > 0 ? <ReviewTable items={data.items} /> : null}
        {data && data.total > PAGE ? (
          <div className="row" style={{ marginTop: 12 }}>
            <button className="btn btn-sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
              Previous
            </button>
            <span className="muted small">
              {offset + 1}–{Math.min(offset + PAGE, data.total)} of {data.total}
            </span>
            <button className="btn btn-sm" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>
              Next
            </button>
          </div>
        ) : null}
      </div>
    </div>
  );
}

export default function ReviewsPage() {
  return (
    <RequireAuth>
      <History />
    </RequireAuth>
  );
}

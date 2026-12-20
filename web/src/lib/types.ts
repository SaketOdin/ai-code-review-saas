// Shapes returned by the FastAPI backend (see api/app/gateway/schemas.py).

export type Severity = "critical" | "high" | "medium" | "low" | "info";
export type ReviewStatus = "pending" | "running" | "completed" | "failed";

export interface Org {
  id: string;
  name: string;
  role: string;
  plan: string;
}

export interface Me {
  user: { id: string; email: string };
  orgs: Org[];
  active_org_id: string;
  role: string;
}

export interface Similar {
  review_id: string;
  title: string;
  file: string;
  severity: string;
  score: number;
}

export interface Finding {
  id: string;
  review_id: string;
  file: string;
  line: number;
  end_line: number | null;
  severity: Severity;
  category: string;
  title: string;
  explanation: string;
  suggestion: string;
  line_verified: boolean;
  similar: Similar[];
}

export interface ReviewSummary {
  id: string;
  title: string;
  source: string;
  source_ref: string | null;
  status: ReviewStatus;
  files_changed: number;
  findings: number;
  project_id: string | null;
  created_at: string;
  completed_at: string | null;
}

export interface ReviewDetail extends ReviewSummary {
  summary: string;
  model: string | null;
  stop_reason: string | null;
  error: string | null;
  input_tokens: number;
  output_tokens: number;
  diff: string;
  findings_list: Finding[];
}

export interface Plan {
  id: string;
  name: string;
  monthly_price_usd: number;
  reviews_per_month: number;
  followups_per_month: number;
  requests_per_minute: number;
  max_diff_kb: number;
  max_seats: number;
  features: string[];
}

export interface Metric {
  used: number;
  limit: number;
  remaining: number;
}

export interface Usage {
  plan: Plan;
  period: string;
  resets_at: string;
  reviews: Metric;
  followups: Metric;
}

export interface Project {
  id: string;
  name: string;
  rules: string[];
  created_at: string;
}

export interface AuditEntry {
  id: string;
  action: string;
  actor_user_id: string | null;
  target_type: string | null;
  target_id: string | null;
  details: Record<string, unknown>;
  created_at: string;
}

export interface Stats {
  window_days: number;
  reviews_by_status: Record<string, number>;
  findings_by_severity: Record<Severity, number>;
}

export interface Meta {
  demo_mode: boolean;
  llm_provider: string;
  model: string;
  billing_provider: string;
}

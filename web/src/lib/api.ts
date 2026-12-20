/**
 * Browser API client. All calls go to same-origin `/api/v1/...`, which the Next.js route
 * handler in `src/app/api/[...path]/route.ts` proxies to the FastAPI gateway, so the
 * httpOnly auth cookies stay first-party.
 *
 * - Unsafe methods echo the `crs_csrf` cookie in `X-CSRF-Token` (double-submit CSRF).
 * - A 401 with reason "expired" triggers one silent refresh, then the call is retried.
 */
import { readSse, type SseEvent } from "./sse";

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export interface ApiDeps {
  fetch: typeof fetch;
  getCookie: (name: string) => string | undefined;
}

export function readCookie(cookieString: string, name: string): string | undefined {
  for (const part of cookieString.split(";")) {
    const [k, ...rest] = part.trim().split("=");
    if (k === name) return decodeURIComponent(rest.join("="));
  }
  return undefined;
}

const browserDeps = (): ApiDeps => ({
  fetch: (...args) => fetch(...args),
  getCookie: (name) => (typeof document === "undefined" ? undefined : readCookie(document.cookie, name)),
});

const UNSAFE = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export function buildHeaders(init: RequestInit, deps: ApiDeps): Headers {
  const headers = new Headers(init.headers);
  const method = (init.method ?? "GET").toUpperCase();
  if (UNSAFE.has(method)) {
    const csrf = deps.getCookie("crs_csrf");
    if (csrf) headers.set("X-CSRF-Token", csrf);
  }
  if (init.body && typeof init.body === "string" && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  return headers;
}

async function toError(res: Response): Promise<ApiError> {
  try {
    const body = await res.json();
    const e = body?.error ?? {};
    return new ApiError(res.status, e.code ?? "error", e.message ?? res.statusText, e.details ?? {});
  } catch {
    return new ApiError(res.status, "error", res.statusText || `HTTP ${res.status}`);
  }
}

let refreshing: Promise<boolean> | null = null;

async function refreshSession(deps: ApiDeps): Promise<boolean> {
  refreshing ??= deps
    .fetch("/api/v1/auth/refresh", {
      method: "POST",
      credentials: "same-origin",
      headers: buildHeaders({ method: "POST" }, deps),
    })
    .then((r) => r.ok)
    .catch(() => false)
    .finally(() => {
      refreshing = null;
    });
  return refreshing;
}

/** Fetch with CSRF + one transparent refresh; returns the raw Response (status ok). */
export async function apiRaw(path: string, init: RequestInit = {}, deps: ApiDeps = browserDeps()): Promise<Response> {
  const doFetch = () =>
    deps.fetch(path, { ...init, credentials: "same-origin", headers: buildHeaders(init, deps) });
  let res = await doFetch();
  if (res.status === 401 && !path.startsWith("/api/v1/auth/")) {
    const err = await toError(res.clone());
    if (err.details.reason === "expired" && (await refreshSession(deps))) res = await doFetch();
  }
  if (!res.ok) throw await toError(res);
  return res;
}

export async function api<T>(path: string, init: RequestInit = {}, deps?: ApiDeps): Promise<T> {
  const res = await apiRaw(path, init, deps);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

/** Open an SSE endpoint (GET or POST) and dispatch its events. */
export async function apiStream(
  path: string,
  init: RequestInit,
  onEvent: (ev: SseEvent) => void,
  deps?: ApiDeps,
): Promise<void> {
  const res = await apiRaw(path, { ...init, headers: { Accept: "text/event-stream", ...(init.headers ?? {}) } }, deps);
  if (!res.body) throw new ApiError(500, "no_body", "empty stream");
  await readSse(res.body, onEvent);
}

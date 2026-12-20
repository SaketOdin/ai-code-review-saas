/**
 * Backend-for-frontend proxy helpers: forward browser requests to the FastAPI gateway.
 *
 * Only an allow-list of request headers is forwarded (cookies, CSRF, content type, org,
 * origin, request id). Hop-by-hop headers are dropped both ways. `Set-Cookie` headers from
 * the backend are passed through individually so the browser stores every cookie.
 */

export const FORWARD_REQUEST_HEADERS = [
  "accept",
  "content-type",
  "cookie",
  "origin",
  "x-csrf-token",
  "x-org-id",
  "x-request-id",
  "authorization",
  "stripe-signature",
] as const;

const HOP_BY_HOP = new Set([
  "connection",
  "keep-alive",
  "transfer-encoding",
  "te",
  "trailer",
  "upgrade",
  "proxy-authenticate",
  "proxy-authorization",
  "content-length",
  "content-encoding",
  "set-cookie",
]);

export function apiOrigin(env: Record<string, string | undefined> = process.env): string {
  return (env.API_ORIGIN ?? "http://127.0.0.1:8000").replace(/\/+$/, "");
}

/** Only `/api/v1/...` paths built from safe segments may be proxied. */
export function upstreamPath(segments: string[]): string | null {
  if (segments.length < 2 || segments[0] !== "v1") return null;
  if (segments.some((s) => s === "" || s === "." || s === ".." || /[^A-Za-z0-9._~-]/.test(s))) return null;
  return `/api/${segments.join("/")}`;
}

export function buildUpstreamHeaders(incoming: Headers, clientIp: string | null): Headers {
  const out = new Headers();
  for (const name of FORWARD_REQUEST_HEADERS) {
    const v = incoming.get(name);
    if (v) out.set(name, v);
  }
  if (clientIp) out.set("x-forwarded-for", clientIp);
  return out;
}

export function buildResponseHeaders(upstream: Headers): Headers {
  const out = new Headers();
  upstream.forEach((value, key) => {
    if (!HOP_BY_HOP.has(key.toLowerCase())) out.set(key, value);
  });
  for (const cookie of upstream.getSetCookie()) out.append("set-cookie", cookie);
  return out;
}

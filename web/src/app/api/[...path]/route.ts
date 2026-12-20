import type { NextRequest } from "next/server";
import { apiOrigin, buildResponseHeaders, buildUpstreamHeaders, upstreamPath } from "@/lib/proxy";

/**
 * Same-origin proxy: /api/v1/* -> FastAPI gateway (API_ORIGIN, read at request time so one
 * image works in every environment). Bodies stream both ways, so SSE review streams pass
 * through without buffering, and the browser's abort propagates upstream.
 */
export const dynamic = "force-dynamic";

const MAX_BODY_BYTES = 4 * 1024 * 1024;

async function proxy(request: NextRequest, ctx: RouteContext<"/api/[...path]">): Promise<Response> {
  const { path } = await ctx.params;
  const target = upstreamPath(path);
  if (!target) {
    return Response.json({ error: { code: "not_found", message: "unknown API path", details: {} } }, { status: 404 });
  }
  const declared = Number(request.headers.get("content-length") ?? 0);
  if (declared > MAX_BODY_BYTES) {
    return Response.json({ error: { code: "payload_too_large", message: "request body too large", details: {} } },
      { status: 413 });
  }
  const hasBody = !["GET", "HEAD"].includes(request.method);
  let upstream: Response;
  try {
    upstream = await fetch(`${apiOrigin()}${target}${request.nextUrl.search}`, {
      method: request.method,
      headers: buildUpstreamHeaders(request.headers, request.headers.get("x-forwarded-for")),
      body: hasBody ? await request.arrayBuffer() : undefined,
      redirect: "manual",
      cache: "no-store",
      signal: request.signal,
    });
  } catch {
    return Response.json(
      { error: { code: "upstream_unavailable", message: "The API is not reachable. Is the backend running?", details: {} } },
      { status: 502 },
    );
  }
  return new Response(upstream.body, { status: upstream.status, headers: buildResponseHeaders(upstream.headers) });
}

export const GET = proxy;
export const POST = proxy;
export const PUT = proxy;
export const DELETE = proxy;

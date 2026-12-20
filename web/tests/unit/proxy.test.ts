import { describe, expect, it } from "vitest";
import { apiOrigin, buildResponseHeaders, buildUpstreamHeaders, upstreamPath } from "@/lib/proxy";

describe("upstreamPath", () => {
  it("allows only /api/v1 paths made of safe segments", () => {
    expect(upstreamPath(["v1", "reviews", "abc-123"])).toBe("/api/v1/reviews/abc-123");
    expect(upstreamPath(["v2", "x"])).toBeNull();
    expect(upstreamPath(["v1"])).toBeNull();
    expect(upstreamPath(["v1", ".."])).toBeNull();
    expect(upstreamPath(["v1", "a/b"])).toBeNull();
    expect(upstreamPath(["v1", "a?b"])).toBeNull();
  });
});

describe("headers", () => {
  it("forwards only allow-listed request headers", () => {
    const h = buildUpstreamHeaders(
      new Headers({ cookie: "a=1", "x-csrf-token": "t", host: "evil", "x-org-id": "o", connection: "keep-alive" }),
      "1.2.3.4",
    );
    expect(h.get("cookie")).toBe("a=1");
    expect(h.get("x-csrf-token")).toBe("t");
    expect(h.get("x-org-id")).toBe("o");
    expect(h.get("host")).toBeNull();
    expect(h.get("connection")).toBeNull();
    expect(h.get("x-forwarded-for")).toBe("1.2.3.4");
  });

  it("passes every Set-Cookie through and drops hop-by-hop headers", () => {
    const up = new Headers();
    up.append("set-cookie", "crs_access=a; HttpOnly");
    up.append("set-cookie", "crs_csrf=c");
    up.set("content-type", "text/event-stream");
    up.set("transfer-encoding", "chunked");
    const out = buildResponseHeaders(up);
    expect(out.getSetCookie()).toEqual(["crs_access=a; HttpOnly", "crs_csrf=c"]);
    expect(out.get("content-type")).toBe("text/event-stream");
    expect(out.get("transfer-encoding")).toBeNull();
  });

  it("reads API_ORIGIN at call time and trims trailing slashes", () => {
    expect(apiOrigin({ API_ORIGIN: "http://api:8000/" })).toBe("http://api:8000");
    expect(apiOrigin({})).toBe("http://127.0.0.1:8000");
  });
});

import { describe, expect, it, vi } from "vitest";
import { ApiError, api, buildHeaders, readCookie, type ApiDeps } from "@/lib/api";

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

describe("readCookie", () => {
  it("finds a cookie and decodes it", () => {
    expect(readCookie("a=1; crs_csrf=abc%3D; b=2", "crs_csrf")).toBe("abc=");
    expect(readCookie("a=1", "crs_csrf")).toBeUndefined();
  });
});

describe("buildHeaders", () => {
  const deps: ApiDeps = { fetch: vi.fn(), getCookie: () => "tok" };
  it("adds the CSRF header to unsafe methods only", () => {
    expect(buildHeaders({ method: "POST", body: "{}" }, deps).get("X-CSRF-Token")).toBe("tok");
    expect(buildHeaders({ method: "POST", body: "{}" }, deps).get("Content-Type")).toBe("application/json");
    expect(buildHeaders({ method: "GET" }, deps).get("X-CSRF-Token")).toBeNull();
  });
  it("does not force a JSON content type on FormData", () => {
    expect(buildHeaders({ method: "POST", body: new FormData() }, deps).get("Content-Type")).toBeNull();
  });
});

describe("api", () => {
  it("maps the backend error envelope to ApiError", async () => {
    const deps: ApiDeps = {
      fetch: vi.fn(async () => json(402, { error: { code: "quota_exceeded", message: "quota", details: {} } })),
      getCookie: () => undefined,
    };
    await expect(api("/api/v1/reviews", { method: "POST", body: "{}" }, deps)).rejects.toMatchObject({
      status: 402,
      code: "quota_exceeded",
    });
  });

  it("refreshes once on an expired access token and retries", async () => {
    const calls: string[] = [];
    let n = 0;
    const deps: ApiDeps = {
      fetch: vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        calls.push(url);
        if (url.endsWith("/auth/refresh")) return json(200, { ok: true });
        n += 1;
        return n === 1
          ? json(401, { error: { code: "unauthorized", message: "expired", details: { reason: "expired" } } })
          : json(200, { hello: "world" });
      }),
      getCookie: () => "tok",
    };
    await expect(api("/api/v1/me", {}, deps)).resolves.toEqual({ hello: "world" });
    expect(calls).toEqual(["/api/v1/me", "/api/v1/auth/refresh", "/api/v1/me"]);
  });

  it("does not refresh for other 401s", async () => {
    const deps: ApiDeps = {
      fetch: vi.fn(async () => json(401, { error: { code: "unauthorized", message: "nope", details: {} } })),
      getCookie: () => undefined,
    };
    await expect(api("/api/v1/me", {}, deps)).rejects.toBeInstanceOf(ApiError);
    expect(deps.fetch).toHaveBeenCalledTimes(1);
  });
});

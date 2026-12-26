/**
 * guarded() behaviour: auth first, then the limit, and the fail direction.
 * The enumeration test (routes.test.ts) proves every route carries a guard; these
 * prove a guard does what routeGuard.ts says (app-boundaries.md sections 3.1-3.4,
 * 5.2, 5.4, 5.6).
 */

import { afterEach, describe, expect, it, vi } from "vitest";

import { apiKeyAuth, clientKey, guarded, limiter, noAuth, readLimit, specOf } from "../routeGuard.js";

const ok = async () => Response.json({ ok: true });
const ctx = { clientAddress: "203.0.113.9" };

function req(headers: Record<string, string> = {}): Request {
  return new Request("http://localhost/r", { method: "POST", headers });
}

afterEach(() => {
  limiter.reset();
  vi.restoreAllMocks();
});

describe("limit", () => {
  it("answers 429 with Retry-After once over the limit", async () => {
    const h = guarded({ scope: "t-429", kind: "spend", auth: noAuth(), limit: 2 }, ok);
    expect((await h(req(), ctx)).status).toBe(200);
    expect((await h(req(), ctx)).status).toBe(200);
    const over = await h(req(), ctx);
    expect(over.status).toBe(429);
    expect(Number(over.headers.get("retry-after"))).toBeGreaterThanOrEqual(1);
  });

  it("keeps one bucket per scope", async () => {
    const a = guarded({ scope: "t-a", kind: "spend", auth: noAuth(), limit: 1 }, ok);
    const b = guarded({ scope: "t-b", kind: "spend", auth: noAuth(), limit: 1 }, ok);
    expect((await a(req(), ctx)).status).toBe(200);
    expect((await b(req(), ctx)).status).toBe(200);
  });

  it.each(["spend", "write"] as const)("%s fails closed when the limiter cannot run", async (kind) => {
    vi.spyOn(limiter, "hit").mockImplementation(() => {
      throw new Error("store unreachable");
    });
    const h = guarded({ scope: `t-${kind}`, kind, auth: noAuth() }, ok);
    const res = await h(req(), ctx);
    expect(res.status).toBe(503);
    expect(await res.json()).toEqual({ error: "rate_limit_unavailable" });
  });

  it("read fails open and logs it", async () => {
    vi.spyOn(limiter, "hit").mockImplementation(() => {
      throw new Error("store unreachable");
    });
    const logged = vi.spyOn(console, "error").mockImplementation(() => {});
    const h = guarded({ scope: "t-read", kind: "read", auth: noAuth() }, ok);
    expect((await h(req(), ctx)).status).toBe(200);
    expect(logged).toHaveBeenCalledWith("route_guard.limiter_error", expect.objectContaining({ fail: "open" }));
  });

  it("keys by a salted hash of the address, never the raw address", () => {
    const key = clientKey(undefined, "203.0.113.9");
    expect(key.startsWith("addr:")).toBe(true);
    expect(key).not.toContain("203.0.113.9");
  });
});

describe("auth", () => {
  it("refuses with 503 when the key is unset and auth is not disabled", async () => {
    const h = guarded({ scope: "t-auth1", kind: "spend", auth: apiKeyAuth({}) }, ok);
    expect((await h(req(), ctx)).status).toBe(503);
  });

  it("serves without a key only when AUTH_DISABLED=1", async () => {
    const h = guarded({ scope: "t-auth2", kind: "spend", auth: apiKeyAuth({ AUTH_DISABLED: "1" }) }, ok);
    expect((await h(req(), ctx)).status).toBe(200);
  });

  it("checks the key: wrong is 401, right is 200", async () => {
    const h = guarded({ scope: "t-auth3", kind: "spend", auth: apiKeyAuth({ AGENT_API_KEY: "sekret" }) }, ok);
    expect((await h(req({ "x-api-key": "wrong" }), ctx)).status).toBe(401);
    expect((await h(req(), ctx)).status).toBe(401);
    expect((await h(req({ "x-api-key": "sekret" }), ctx)).status).toBe(200);
  });

  it("counts after auth: a refused call never uses up the limit", async () => {
    const h = guarded({ scope: "t-auth4", kind: "spend", auth: apiKeyAuth({ AGENT_API_KEY: "k" }), limit: 1 }, ok);
    expect((await h(req({ "x-api-key": "bad" }), ctx)).status).toBe(401);
    expect((await h(req({ "x-api-key": "k" }), ctx)).status).toBe(200);
  });

  it("reports which auth a route declares", () => {
    const h = guarded({ scope: "t-spec", kind: "read", auth: apiKeyAuth({ AGENT_API_KEY: "k" }) }, ok);
    expect(specOf(h)).toMatchObject({ scope: "t-spec", kind: "read", auth: "api_key" });
  });
});

describe("configuration", () => {
  it("uses the default when unset, never unlimited", () => {
    expect(readLimit({}, "spend")).toBe(20);
  });

  it("uses a configured value", () => {
    expect(readLimit({ ROUTE_LIMIT_READ_PER_MIN: "7" }, "read")).toBe(7);
  });

  it.each(["0", "-5", "lots", "1.5"])("refuses %s at load", (raw) => {
    expect(() => readLimit({ ROUTE_LIMIT_SPEND_PER_MIN: raw }, "spend")).toThrow(/ROUTE_LIMIT_SPEND_PER_MIN/);
  });
});

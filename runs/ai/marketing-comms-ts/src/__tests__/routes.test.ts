// Route enumeration (app-boundaries.md section 2.2): every route must carry an auth guard or sit
// on an explicit public list with a one-line reason; a stale list entry fails; a listed route
// that already guards itself fails.
//
// What this CANNOT see (section 2.3): a guard that is registered but whose result is ignored, a
// guard behind a branch, a guard implemented inside a handler or a helper (only the tagged
// middleware from `keyGuard` counts), and middleware registered with `app.use` (method ALL),
// which this test refuses outright so it cannot hide a route.
import { Hono } from "hono";
import { describe, expect, it } from "vitest";
import { createApp, isAuthGuard, keyGuard } from "../api.js";
import { loadConfig } from "../config.js";
import { ScriptedClient } from "../model/scripted.js";

const PUBLIC: Record<string, string> = {
  "GET /healthz": "liveness probe; returns a constant, calls no model, spends nothing",
};

export function findProblems(app: Hono, publicList: Record<string, string>): string[] {
  const problems: string[] = [];
  const byRoute = new Map<string, boolean>();
  for (const r of app.routes) {
    if (r.method === "ALL") {
      problems.push(`ALL-method middleware at ${r.path} (cannot be enumerated)`);
      continue;
    }
    const k = `${r.method} ${r.path}`;
    byRoute.set(k, (byRoute.get(k) ?? false) || isAuthGuard(r.handler));
  }
  for (const [k, guarded] of byRoute) {
    const listed = Object.hasOwn(publicList, k);
    if (!guarded && !listed) {
      problems.push(`unguarded and not public: ${k}`);
    }
    if (guarded && listed) {
      problems.push(`listed public but already guards itself: ${k}`);
    }
  }
  for (const k of Object.keys(publicList)) {
    if (!byRoute.has(k)) {
      problems.push(`stale public entry: ${k}`);
    }
  }
  for (const [k, reason] of Object.entries(publicList)) {
    if (reason.trim().length === 0) {
      problems.push(`public entry without a reason: ${k}`);
    }
  }
  return problems;
}

const cfg = loadConfig({
  MARKETING_COMMS_API_KEY: "shared-secret-0123456789",
  MARKETING_COMMS_SCRIPTED: "1",
});
const real = () =>
  createApp({ config: cfg, client: new ScriptedClient([]), logger: { log: () => undefined } });

describe("route enumeration", () => {
  it("the real app has no unguarded, stale or redundant route", () => {
    expect(findProblems(real(), PUBLIC)).toEqual([]);
  });

  it("the real app has the routes the design names (the walk is not vacuous)", () => {
    const keys = real().routes.map((r) => `${r.method} ${r.path}`);
    expect(keys).toContain("POST /generate");
    expect(keys).toContain("GET /healthz");
  });

  // The check must be able to fail (verification.md section 3): feed it each violation.
  it("catches an unguarded route", () => {
    const app = new Hono();
    app.get("/healthz", (c) => c.text("ok"));
    app.post("/oops", (c) => c.text("ok"));
    expect(findProblems(app, PUBLIC)).toEqual(["unguarded and not public: POST /oops"]);
  });

  it("catches a stale public entry", () => {
    const app = new Hono();
    expect(findProblems(app, PUBLIC)).toEqual(["stale public entry: GET /healthz"]);
  });

  it("catches a public route that already guards itself", () => {
    const app = new Hono();
    app.get("/healthz", keyGuard("shared-secret-0123456789"), (c) => c.text("ok"));
    expect(findProblems(app, PUBLIC)).toEqual([
      "listed public but already guards itself: GET /healthz",
    ]);
  });

  it("refuses ALL-method middleware, which would hide routes from the walk", () => {
    const app = new Hono();
    app.use("*", async (_c, next) => next());
    app.get("/healthz", (c) => c.text("ok"));
    expect(findProblems(app, PUBLIC).some((p) => p.startsWith("ALL-method"))).toBe(true);
  });

  it("catches a public entry with no reason", () => {
    const app = new Hono();
    app.get("/healthz", (c) => c.text("ok"));
    expect(findProblems(app, { "GET /healthz": " " })).toEqual([
      "public entry without a reason: GET /healthz",
    ]);
  });
});

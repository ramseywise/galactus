/**
 * Route guards: one declaration per HTTP route of who may call it and how often.
 *
 * Every route createApp() serves either wraps its handler in guarded(...) or is
 * listed, with a reason, in PUBLIC in __tests__/routes.test.ts. That test walks the
 * Express router and fails on a bare route, so a new route cannot ship without
 * someone deciding its auth and its limit (app-boundaries.md sections 2.1-2.4).
 *
 * What a guard does, in order:
 *
 * 1. Runs the route's auth. A refusal answers what the auth answers (401, or 503
 *    when it cannot run); nothing is counted.
 * 2. Counts the request against the route's limit, keyed by the authenticated
 *    principal or, with none, by a salted hash of the client address (section 3.4).
 *    The raw address is never stored or logged.
 * 3. Over the limit: 429 with Retry-After. The limiter itself failing: a spend or
 *    write route answers 503 rate_limit_unavailable (fails closed); a read route
 *    lets the request through and logs fail: "open" (section 3.1, contract 6).
 *
 * Limits come from the environment, read once at load (section 5.4):
 *
 *   ROUTE_LIMIT_SPEND_PER_MIN   default 20   routes that call a model (spend tokens)
 *   ROUTE_LIMIT_WRITE_PER_MIN   default 30   routes that change stored state
 *   ROUTE_LIMIT_READ_PER_MIN    default 120  routes that only read
 *
 * Unset means the default, never unlimited (section 5.2). A value that is not a
 * positive whole number stops the process at load.
 *
 * Windows (section 3.3): one minute, sliding. 20 model calls a minute is above what
 * one person typing produces and well below what a loop or a scraper produces, so a
 * spend route bounds one key's cost to minutes of tokens, not hours. Reads are
 * cheap; their limit only stops a runaway client.
 *
 * The limiter is in-process (section 3.6): with N processes or replicas each keeps
 * its own count, so the effective limit is N times the configured one, and a
 * restart resets it. Run one process, divide the limit by N, or replace `limiter`
 * with a shared store before scaling out. Behind a proxy every request shares the
 * proxy's address unless Express's "trust proxy" is set for that proxy.
 *
 * This limits request rate. It is not a spend cap: a token budget per tenant,
 * reserved before the call and settled after it, is ai-reliability-contract.md
 * section 4 and is not built here.
 *
 * Framework-agnostic on purpose, like api/handler.ts: a guarded handler is a plain
 * (Request, context) => Response function that app.ts adapts to Express.
 */

import { createHash, randomBytes, timingSafeEqual } from "node:crypto";

export type Kind = "spend" | "write" | "read";
export type AuthName = "api_key" | "none";

export interface GuardSpec {
  scope: string;
  kind: Kind;
  auth: AuthName;
  limit: number;
}

export interface RequestContext {
  /** The caller's address as the server sees it (Express: req.ip). */
  clientAddress?: string;
}

export type Handler = (req: Request, ctx: RequestContext) => Promise<Response>;

export type AuthOutcome = { ok: true; principal?: string } | { ok: false; response: Response };

export interface Auth {
  name: AuthName;
  check(req: Request): AuthOutcome;
}

type Env = Record<string, string | undefined>;

/** Marks a guarded handler; specOf() reads it. Symbol.for so a re-imported module still matches. */
export const ROUTE_GUARD = Symbol.for("routeGuard");

const WINDOW_MS = 60_000;
const DEFAULTS: Record<Kind, number> = { spend: 20, write: 30, read: 120 };
// Above this many tracked keys, empty buckets are dropped on the next hit.
const PRUNE_ABOVE = 10_000;
// Per-process salt: an address hash cannot be reversed from a log line or a dump,
// and it does not link one process's buckets to another's.
const SALT = randomBytes(16);

/** The configured per-minute limit for one kind, or its default when unset. Throws on anything else. */
export function readLimit(env: Env, kind: Kind): number {
  const name = `ROUTE_LIMIT_${kind.toUpperCase()}_PER_MIN`;
  const raw = env[name];
  if (raw === undefined || raw === "") {
    return DEFAULTS[kind];
  }
  const value = Number(raw);
  if (!Number.isInteger(value) || value <= 0) {
    throw new Error(`${name} must be a positive whole number, got ${JSON.stringify(raw)}`);
  }
  return value;
}

export const LIMITS: Record<Kind, number> = {
  spend: readLimit(process.env, "spend"),
  write: readLimit(process.env, "write"),
  read: readLimit(process.env, "read"),
};

/** Sliding one-minute window per (scope, key). In-process: see the module header. */
export class SlidingWindowLimiter {
  private hits = new Map<string, number[]>();

  /** Record a hit. Returns null when allowed, else the seconds until a slot frees. */
  hit(scope: string, key: string, limit: number, windowMs: number = WINDOW_MS): number | null {
    const now = Date.now();
    const bucketKey = `${scope}\u0000${key}`;
    const bucket = (this.hits.get(bucketKey) ?? []).filter((t) => t > now - windowMs);
    if (bucket.length >= limit) {
      this.hits.set(bucketKey, bucket);
      return Math.max(1, Math.ceil(((bucket[0] ?? now) + windowMs - now) / 1000));
    }
    bucket.push(now);
    this.hits.set(bucketKey, bucket);
    if (this.hits.size > PRUNE_ABOVE) {
      for (const [k, times] of this.hits) {
        if (times.every((t) => t <= now - windowMs)) {
          this.hits.delete(k);
        }
      }
    }
    return null;
  }

  reset(): void {
    this.hits.clear();
  }
}

export const limiter = new SlidingWindowLimiter();

/** The bucket key: the principal when there is one, else a salted address hash. */
export function clientKey(principal: string | undefined, address: string | undefined): string {
  if (principal) {
    return `principal:${principal}`;
  }
  const hash = createHash("sha256").update(SALT).update(address ?? "unknown").digest("hex");
  return `addr:${hash.slice(0, 32)}`;
}

/** No sign-in. A guarded route with this auth is flagged by routes.test.ts. */
export function noAuth(): Auth {
  return { name: "none", check: () => ({ ok: true }) };
}

const sha = (s: string) => createHash("sha256").update(s).digest();

/**
 * The x-api-key header must equal AGENT_API_KEY. With no key configured the route
 * answers 503 (section 5.6: auth that cannot run never lets a call through), unless
 * AUTH_DISABLED=1 says local development on purpose.
 */
export function apiKeyAuth(env: Env = process.env): Auth {
  const expected = env.AGENT_API_KEY;
  const disabled = env.AUTH_DISABLED === "1";
  return {
    name: "api_key",
    check(req) {
      if (!expected) {
        if (disabled) {
          return { ok: true };
        }
        return { ok: false, response: Response.json({ error: "auth_not_configured" }, { status: 503 }) };
      }
      const given = req.headers.get("x-api-key") ?? "";
      // Compare digests so the comparison takes the same time whatever the lengths.
      if (!timingSafeEqual(sha(given), sha(expected))) {
        return { ok: false, response: Response.json({ error: "unauthorized" }, { status: 401 }) };
      }
      return { ok: true, principal: `key:${sha(expected).toString("hex").slice(0, 12)}` };
    },
  };
}

export interface GuardOptions {
  scope: string;
  kind: Kind;
  auth: Auth;
  /** Requests per minute; defaults to LIMITS[kind]. */
  limit?: number;
}

export type GuardedHandler = Handler & { [ROUTE_GUARD]: GuardSpec };

/** Wrap a handler with auth, then the limit. See the module header for the order. */
export function guarded(opts: GuardOptions, handler: Handler): GuardedHandler {
  const spec: GuardSpec = {
    scope: opts.scope,
    kind: opts.kind,
    auth: opts.auth.name,
    limit: opts.limit ?? LIMITS[opts.kind],
  };

  const wrapped: Handler = async (req, ctx) => {
    const outcome = opts.auth.check(req);
    if (!outcome.ok) {
      return outcome.response;
    }

    let retryAfter: number | null;
    try {
      retryAfter = limiter.hit(spec.scope, clientKey(outcome.principal, ctx.clientAddress), spec.limit);
    } catch (err) {
      if (spec.kind === "read") {
        console.error("route_guard.limiter_error", { scope: spec.scope, fail: "open", error: String(err) });
        return handler(req, ctx);
      }
      console.error("route_guard.limiter_error", { scope: spec.scope, fail: "closed", error: String(err) });
      return Response.json({ error: "rate_limit_unavailable" }, { status: 503 });
    }

    if (retryAfter !== null) {
      return Response.json(
        { error: "rate_limited" },
        { status: 429, headers: { "retry-after": String(retryAfter) } },
      );
    }
    return handler(req, ctx);
  };

  return Object.assign(wrapped, { [ROUTE_GUARD]: spec });
}

/** The guard a handler carries, if any. */
export function specOf(handler: unknown): GuardSpec | undefined {
  if (typeof handler !== "function") {
    return undefined;
  }
  return (handler as Partial<Record<typeof ROUTE_GUARD, GuardSpec>>)[ROUTE_GUARD];
}

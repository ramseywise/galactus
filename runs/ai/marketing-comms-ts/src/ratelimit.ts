// A per-process, in-memory fixed-window limiter. Hono ships no rate-limit middleware (checked:
// hono/dist/middleware has none), so this is hand-written, as the plan allowed.
//
// Fail direction (app-boundaries.md section 3.1): this guards model spend, so it fails CLOSED.
// `check` throws when it cannot decide (table full of live callers); the API turns a throw into
// 503, never a pass. Per-process: N workers is N times the limit, accepted in DESIGN.md (D8).
import { createHash } from "node:crypto";

export interface RateDecision {
  allowed: boolean;
  retryAfterSeconds: number;
}

export interface RateLimiter {
  check(callerAddress: string): RateDecision;
}

export interface RateLimiterOptions {
  limit: number;
  windowMs: number;
  /** Salt for the address hash, so the table is not a list of addresses. */
  salt: string;
  now?: () => number;
  maxKeys?: number;
}

export function createRateLimiter(opts: RateLimiterOptions): RateLimiter & {
  keys(): IterableIterator<string>;
} {
  const now = opts.now ?? Date.now;
  const maxKeys = opts.maxKeys ?? 10_000;
  const table = new Map<string, { windowStart: number; count: number }>();

  const prune = (t: number): void => {
    for (const [k, v] of table) {
      if (t - v.windowStart >= opts.windowMs) {
        table.delete(k);
      }
    }
  };

  return {
    keys: () => table.keys(),
    check(callerAddress) {
      const t = now();
      const key = createHash("sha256")
        .update(opts.salt)
        .update("\0")
        .update(callerAddress)
        .digest("hex");
      let entry = table.get(key);
      if (entry !== undefined && t - entry.windowStart >= opts.windowMs) {
        table.delete(key);
        entry = undefined;
      }
      if (entry === undefined) {
        if (table.size >= maxKeys) {
          prune(t);
        }
        if (table.size >= maxKeys) {
          throw new Error("rate limiter at capacity");
        }
        entry = { windowStart: t, count: 0 };
        table.set(key, entry);
      }
      entry.count += 1;
      if (entry.count > opts.limit) {
        const retry = Math.max(1, Math.ceil((entry.windowStart + opts.windowMs - t) / 1000));
        return { allowed: false, retryAfterSeconds: retry };
      }
      return { allowed: true, retryAfterSeconds: 0 };
    },
  };
}

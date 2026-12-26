import { describe, expect, it } from "vitest";
import { createRateLimiter } from "../ratelimit.js";

describe("createRateLimiter", () => {
  it("allows up to the limit in a window, then refuses with a retry hint", () => {
    let now = 1_000_000;
    const rl = createRateLimiter({ limit: 2, windowMs: 60_000, salt: "s", now: () => now });
    expect(rl.check("1.2.3.4").allowed).toBe(true);
    expect(rl.check("1.2.3.4").allowed).toBe(true);
    const third = rl.check("1.2.3.4");
    expect(third.allowed).toBe(false);
    expect(third.retryAfterSeconds).toBeGreaterThan(0);
    expect(rl.check("5.6.7.8").allowed).toBe(true); // separate caller, separate budget
    now += 60_001;
    expect(rl.check("1.2.3.4").allowed).toBe(true); // window rolled
  });

  it("never stores the raw address", () => {
    const rl = createRateLimiter({ limit: 5, windowMs: 1000, salt: "s", now: () => 0 });
    rl.check("203.0.113.9");
    expect([...rl.keys()].join(",")).not.toContain("203.0.113.9");
  });

  it("different salts give different keys", () => {
    const a = createRateLimiter({ limit: 5, windowMs: 1000, salt: "a", now: () => 0 });
    const b = createRateLimiter({ limit: 5, windowMs: 1000, salt: "b", now: () => 0 });
    a.check("x");
    b.check("x");
    expect([...a.keys()]).not.toEqual([...b.keys()]);
  });

  it("throws (so the caller fails closed) when the table is full of live callers", () => {
    const rl = createRateLimiter({
      limit: 5,
      windowMs: 60_000,
      salt: "s",
      now: () => 0,
      maxKeys: 3,
    });
    rl.check("a");
    rl.check("b");
    rl.check("c");
    expect(() => rl.check("d")).toThrow(/capacity/);
  });

  it("prunes expired entries before declaring capacity", () => {
    let now = 0;
    const rl = createRateLimiter({
      limit: 5,
      windowMs: 1000,
      salt: "s",
      now: () => now,
      maxKeys: 2,
    });
    rl.check("a");
    rl.check("b");
    now = 5000;
    expect(() => rl.check("c")).not.toThrow();
  });
});

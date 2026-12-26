import { describe, expect, it } from "vitest";
import { FixtureClient, ScriptedClient } from "../scripted.js";
import type { ModelRequest } from "../client.js";

const req = (prompt = "p"): ModelRequest => ({
  system: "s",
  prompt,
  maxTokens: 100,
  timeoutMs: 1000,
});

describe("ScriptedClient", () => {
  it("returns queued responses in FIFO order and records each request", async () => {
    const c = new ScriptedClient(["first", "second"]);
    expect((await c.complete(req("a"))).text).toBe("first");
    expect((await c.complete(req("b"))).text).toBe("second");
    expect(c.requests.map((r) => r.prompt)).toEqual(["a", "b"]);
  });

  it("throws on an empty queue instead of returning a default", async () => {
    const c = new ScriptedClient(["only"]);
    await c.complete(req());
    await expect(c.complete(req())).rejects.toThrow(/no response queued/);
    expect(c.requests).toHaveLength(2);
  });

  it("rejects with a queued Error, so a failing model can be scripted", async () => {
    const c = new ScriptedClient([new Error("boom")]);
    await expect(c.complete(req())).rejects.toThrow("boom");
  });
});

describe("FixtureClient", () => {
  it("answers every call with the same text and records requests", async () => {
    const c = new FixtureClient("fixed");
    expect((await c.complete(req())).text).toBe("fixed");
    expect((await c.complete(req())).text).toBe("fixed");
    expect(c.requests).toHaveLength(2);
  });
});

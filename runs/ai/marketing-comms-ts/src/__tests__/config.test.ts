import { describe, expect, it } from "vitest";
import { ConfigError, loadConfig } from "../config.js";

const KEY = "shared-secret-0123456789";
const ok = { MARKETING_COMMS_API_KEY: KEY, ANTHROPIC_API_KEY: "sk-ant-xyz-secret" };

describe("loadConfig", () => {
  it("loads defaults for a minimal valid real-mode environment", () => {
    const c = loadConfig(ok);
    expect(c.mode).toBe("anthropic");
    expect(c.rateLimitPerMinute).toBe(10);
    expect(c.maxBodyBytes).toBeGreaterThan(0);
    expect(c.sharedKey).toBe(KEY);
  });

  it("scripted mode needs the explicit flag and no model key", () => {
    const c = loadConfig({ MARKETING_COMMS_API_KEY: KEY, MARKETING_COMMS_SCRIPTED: "1" });
    expect(c.mode).toBe("scripted");
  });

  it("refuses with neither a model key nor the scripted flag (no default client)", () => {
    expect(() => loadConfig({ MARKETING_COMMS_API_KEY: KEY })).toThrow(ConfigError);
    expect(() => loadConfig({ MARKETING_COMMS_API_KEY: KEY })).toThrow(/ANTHROPIC_API_KEY/);
  });

  it("refuses when both a model key and the scripted flag are set (ambiguous)", () => {
    expect(() => loadConfig({ ...ok, MARKETING_COMMS_SCRIPTED: "1" })).toThrow(/ambiguous|both/i);
  });

  it("refuses without the shared auth key, and with a short one", () => {
    expect(() => loadConfig({ ANTHROPIC_API_KEY: "sk" })).toThrow(/MARKETING_COMMS_API_KEY/);
    expect(() => loadConfig({ ...ok, MARKETING_COMMS_API_KEY: "short" })).toThrow(
      /MARKETING_COMMS_API_KEY/,
    );
  });

  it("only the exact value 1 turns scripted mode on", () => {
    expect(() =>
      loadConfig({ MARKETING_COMMS_API_KEY: KEY, MARKETING_COMMS_SCRIPTED: "true" }),
    ).toThrow(ConfigError);
  });

  it.each(["0", "-3", "abc", "1.5", ""])("rejects unsatisfiable rate limit %j at load", (v) => {
    expect(() => loadConfig({ ...ok, MARKETING_COMMS_RATE_LIMIT_PER_MINUTE: v })).toThrow(
      /MARKETING_COMMS_RATE_LIMIT_PER_MINUTE/,
    );
  });

  it("rejects a non-positive body cap and timeout", () => {
    expect(() => loadConfig({ ...ok, MARKETING_COMMS_MAX_BODY_BYTES: "0" })).toThrow(
      /MARKETING_COMMS_MAX_BODY_BYTES/,
    );
    expect(() => loadConfig({ ...ok, MARKETING_COMMS_MODEL_TIMEOUT_MS: "-1" })).toThrow(
      /MARKETING_COMMS_MODEL_TIMEOUT_MS/,
    );
  });

  it("error text names the variable and never a secret value", () => {
    for (const env of [
      { ...ok, MARKETING_COMMS_RATE_LIMIT_PER_MINUTE: "-1" },
      { ...ok, MARKETING_COMMS_API_KEY: "tiny" },
      { ...ok, MARKETING_COMMS_SCRIPTED: "1" },
    ]) {
      try {
        loadConfig(env);
        expect.unreachable("should have thrown");
      } catch (e) {
        const msg = String((e as Error).message);
        expect(msg).not.toContain("sk-ant-xyz-secret");
        expect(msg).not.toContain("tiny");
        expect(msg).not.toContain(KEY);
      }
    }
  });
});

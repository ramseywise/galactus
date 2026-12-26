import { describe, expect, it } from "vitest";
import { loadConfig } from "../config.js";
import { FixtureClient } from "../model/scripted.js";
import { buildClient } from "../server.js";

const KEY = "shared-secret-0123456789";

describe("buildClient", () => {
  it("scripted mode builds the fixture client and reads no API key", () => {
    const c = buildClient(
      loadConfig({ MARKETING_COMMS_API_KEY: KEY, MARKETING_COMMS_SCRIPTED: "1" }),
      {},
    );
    expect(c).toBeInstanceOf(FixtureClient);
  });

  it("anthropic mode constructs the adapter from the environment (no network call)", () => {
    const env = { MARKETING_COMMS_API_KEY: KEY, ANTHROPIC_API_KEY: "sk-ant-test" };
    expect(typeof buildClient(loadConfig(env), env).complete).toBe("function");
  });

  it("anthropic mode with the key missing from the env refuses, never a default client", () => {
    const cfg = loadConfig({ MARKETING_COMMS_API_KEY: KEY, ANTHROPIC_API_KEY: "sk-ant-test" });
    expect(() => buildClient(cfg, {})).toThrow(/ANTHROPIC_API_KEY/);
  });
});

// Wiring: config -> model client -> app -> node server. Kept apart from index.ts so it can be
// imported by a test without starting anything.
import { serve } from "@hono/node-server";
import { createApp } from "./api.js";
import { loadConfig, type Config } from "./config.js";
import { createLogger } from "./logger.js";
import { createAnthropicClient } from "./model/anthropic.js";
import type { ModelClient } from "./model/client.js";
import { FixtureClient } from "./model/scripted.js";

// Canned, contract-valid reply for the explicit scripted mode (a demo without a key).
const DEMO_WORDS = (n: number, w: string): string => Array.from({ length: n }, () => w).join(" ");
export const DEMO_REPLY = JSON.stringify({
  headline: "A partnership built for growth",
  subheadline: "Two teams, one plan",
  column_left: DEMO_WORDS(70, "alpha"),
  column_right: DEMO_WORDS(70, "beta"),
  pull_quote: "Better together",
  cta: "Book a call",
  hero_image: "{{hero_image}}",
  sender_logo: "{{sender_logo}}",
  accent_color: "primary",
});

export function buildClient(config: Config, env: Record<string, string | undefined>): ModelClient {
  if (config.mode === "scripted") {
    return new FixtureClient(DEMO_REPLY);
  }
  return createAnthropicClient({ env, ...(config.model ? { model: config.model } : {}) });
}

export function startServer(env: Record<string, string | undefined>) {
  const config = loadConfig(env);
  const client = buildClient(config, env);
  const app = createApp({
    config,
    client,
    logger: createLogger(),
    secrets: [env.ANTHROPIC_API_KEY ?? ""],
  });
  // Loopback only: there is no TLS or proxy story in this run (out of scope in the plan).
  return serve({ fetch: app.fetch, port: config.port, hostname: "127.0.0.1" });
}

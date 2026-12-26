// Configuration, validated at load (app-boundaries.md sections 5.2, 5.4, 5.6; contract 6).
//
// Missing or unsatisfiable settings refuse to start; nothing falls back to a default client,
// a default key, or "unlimited". Error text names the variable and never its value.
import { randomBytes } from "node:crypto";
import { DEFAULT_MAX_TOKENS, DEFAULT_TIMEOUT_MS } from "./generate.js";

export class ConfigError extends Error {
  override readonly name = "ConfigError";
}

/** Request caps (design D7). Every string and array in a request schema has a maximum. */
export const LIMITS = {
  maxBriefChars: 2_000,
  maxFacts: 20,
  maxFactChars: 300,
  maxTemplateIdChars: 64,
} as const;

export interface Config {
  /** `anthropic` reads ANTHROPIC_API_KEY at client construction; `scripted` needs no key. */
  mode: "anthropic" | "scripted";
  /** The shared key callers present in `x-api-key`. A shared secret, not tenancy (design). */
  sharedKey: string;
  model: string | undefined;
  port: number;
  maxBodyBytes: number;
  rateLimitPerMinute: number;
  rateLimitSalt: string;
  modelTimeoutMs: number;
  maxTokens: number;
}

type Env = Record<string, string | undefined>;

const MIN_SHARED_KEY_CHARS = 16;

function positiveInt(env: Env, name: string, fallback: number): number {
  const raw = env[name];
  if (raw === undefined) {
    return fallback;
  }
  // A set-but-unusable value is an error, never the default: a typo must fail the deploy.
  if (!/^[0-9]+$/.test(raw) || Number(raw) < 1 || !Number.isSafeInteger(Number(raw))) {
    throw new ConfigError(`${name} must be a positive integer`);
  }
  return Number(raw);
}

export function loadConfig(env: Env): Config {
  const sharedKey = env.MARKETING_COMMS_API_KEY;
  if (sharedKey === undefined || sharedKey.length < MIN_SHARED_KEY_CHARS) {
    throw new ConfigError(
      `MARKETING_COMMS_API_KEY must be set to at least ${MIN_SHARED_KEY_CHARS} characters`,
    );
  }

  const scriptedRaw = env.MARKETING_COMMS_SCRIPTED;
  if (scriptedRaw !== undefined && scriptedRaw !== "1") {
    throw new ConfigError("MARKETING_COMMS_SCRIPTED must be exactly 1 when set");
  }
  const scripted = scriptedRaw === "1";
  const hasModelKey = (env.ANTHROPIC_API_KEY ?? "").trim().length > 0;
  if (scripted && hasModelKey) {
    throw new ConfigError(
      "ambiguous configuration: both ANTHROPIC_API_KEY and MARKETING_COMMS_SCRIPTED are set",
    );
  }
  if (!scripted && !hasModelKey) {
    throw new ConfigError(
      "no model: set ANTHROPIC_API_KEY, or MARKETING_COMMS_SCRIPTED=1 for the scripted demo client",
    );
  }

  return {
    mode: scripted ? "scripted" : "anthropic",
    sharedKey,
    model: env.MARKETING_COMMS_MODEL,
    port: positiveInt(env, "MARKETING_COMMS_PORT", 8787),
    maxBodyBytes: positiveInt(env, "MARKETING_COMMS_MAX_BODY_BYTES", 65_536),
    rateLimitPerMinute: positiveInt(env, "MARKETING_COMMS_RATE_LIMIT_PER_MINUTE", 10),
    rateLimitSalt: randomBytes(16).toString("hex"),
    modelTimeoutMs: positiveInt(env, "MARKETING_COMMS_MODEL_TIMEOUT_MS", DEFAULT_TIMEOUT_MS),
    maxTokens: DEFAULT_MAX_TOKENS,
  };
}

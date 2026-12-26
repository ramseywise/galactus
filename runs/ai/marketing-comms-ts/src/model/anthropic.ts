// The real adapter. Typed and written, but no test or eval ever calls the live API (U3): its
// test drives a stub `fetch` and asserts the request it builds.
import Anthropic from "@anthropic-ai/sdk";
import type { ModelClient, ModelRequest, ModelResult } from "./client.js";

/** Fixed: the endpoint is not configurable in this run (app-boundaries.md section 5.1). */
export const ANTHROPIC_ENDPOINT = "https://api.anthropic.com";
export const DEFAULT_MODEL = "claude-sonnet-5";

export interface AnthropicOptions {
  /** Where the key is read from, once, here. Defaults to the process environment. */
  env?: Record<string, string | undefined>;
  model?: string;
  fetch?: typeof fetch;
}

export function createAnthropicClient(opts: AnthropicOptions = {}): ModelClient {
  const env = opts.env ?? process.env;
  const apiKey = env.ANTHROPIC_API_KEY;
  if (apiKey === undefined || apiKey.trim().length === 0) {
    throw new Error("ANTHROPIC_API_KEY is not set");
  }
  const model = opts.model ?? DEFAULT_MODEL;
  // baseURL is passed explicitly so the SDK does not fall back to ANTHROPIC_BASE_URL.
  // maxRetries 0: the loop owns retry policy (one bounded repair), not the transport.
  const sdk = new Anthropic({
    apiKey,
    baseURL: ANTHROPIC_ENDPOINT,
    maxRetries: 0,
    ...(opts.fetch ? { fetch: opts.fetch } : {}),
  });

  return {
    async complete(req: ModelRequest): Promise<ModelResult> {
      const message = await sdk.messages.create(
        {
          model,
          max_tokens: req.maxTokens,
          system: req.system,
          messages: [{ role: "user", content: req.prompt }],
        },
        { timeout: req.timeoutMs, signal: AbortSignal.timeout(req.timeoutMs) },
      );
      const text = message.content
        .flatMap((block) => (block.type === "text" ? [block.text] : []))
        .join("");
      return { text };
    },
  };
}

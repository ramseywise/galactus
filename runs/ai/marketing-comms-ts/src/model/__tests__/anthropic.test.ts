import { describe, expect, it } from "vitest";
import { req as need } from "../../__tests__/testkit.js";
import { ANTHROPIC_ENDPOINT, DEFAULT_MODEL, createAnthropicClient } from "../anthropic.js";

const KEY = "sk-ant-test-key-do-not-use";

interface Seen {
  url: string;
  init: RequestInit | undefined;
}

function stubFetch(seen: Seen[]): typeof fetch {
  return (async (url: string | URL | Request, init?: RequestInit) => {
    seen.push({ url: String(url), init });
    return new Response(
      JSON.stringify({
        id: "msg_1",
        type: "message",
        role: "assistant",
        model: DEFAULT_MODEL,
        content: [{ type: "text", text: "hello" }],
        stop_reason: "end_turn",
        stop_sequence: null,
        usage: { input_tokens: 1, output_tokens: 1 },
      }),
      { status: 200, headers: { "content-type": "application/json" } },
    );
  }) as typeof fetch;
}

const req = { system: "SYS", prompt: "PROMPT", maxTokens: 321, timeoutMs: 4000 };

describe("createAnthropicClient", () => {
  it("builds the request: model id, max_tokens, timeout signal, key in a header only", async () => {
    const seen: Seen[] = [];
    const client = createAnthropicClient({
      env: { ANTHROPIC_API_KEY: KEY },
      fetch: stubFetch(seen),
    });
    const out = await client.complete(req);
    expect(out.text).toBe("hello");

    expect(seen).toHaveLength(1);
    const { url, init } = need(seen[0]);
    expect(url.startsWith(ANTHROPIC_ENDPOINT)).toBe(true);
    const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
    expect(body.model).toBe(DEFAULT_MODEL);
    expect(body.max_tokens).toBe(321);
    expect(body.system).toBe("SYS");
    const messages = body.messages as { role: string; content: unknown }[];
    expect(messages).toHaveLength(1);
    expect(need(messages[0]).role).toBe("user");
    expect(JSON.stringify(need(messages[0]).content)).toContain("PROMPT");
    expect(init?.signal).toBeInstanceOf(AbortSignal);
    // the key travels in a header and never in the body
    expect(JSON.stringify(body)).not.toContain(KEY);
    expect(new Headers(init?.headers).get("authorization")).toBe(`Bearer ${KEY}`);
  });

  it("ignores ANTHROPIC_BASE_URL: the endpoint is not configurable in this run", async () => {
    const seen: Seen[] = [];
    const client = createAnthropicClient({
      env: { ANTHROPIC_API_KEY: KEY, ANTHROPIC_BASE_URL: "https://evil.example" },
      fetch: stubFetch(seen),
    });
    await client.complete(req);
    expect(need(seen[0]).url.startsWith(ANTHROPIC_ENDPOINT)).toBe(true);
  });

  it("refuses to construct without a key, naming the variable and no value", () => {
    expect(() => createAnthropicClient({ env: {} })).toThrow(/ANTHROPIC_API_KEY/);
    expect(() => createAnthropicClient({ env: { ANTHROPIC_API_KEY: "  " } })).toThrow(
      /ANTHROPIC_API_KEY/,
    );
  });

  it("aborts when the timeout elapses (the signal is live, not decorative)", async () => {
    const hang = ((_url: string | URL | Request, init?: RequestInit) =>
      new Promise((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => reject(new Error("aborted")));
      })) as typeof fetch;
    const client = createAnthropicClient({ env: { ANTHROPIC_API_KEY: KEY }, fetch: hang });
    await expect(client.complete({ ...req, timeoutMs: 20 })).rejects.toThrow();
  });
});

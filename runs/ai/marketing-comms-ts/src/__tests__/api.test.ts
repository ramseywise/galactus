import { describe, expect, it } from "vitest";
import { createApp } from "../api.js";
import { loadConfig, type Config } from "../config.js";
import { ScriptedClient } from "../model/scripted.js";
import { req, draftJson, words } from "./testkit.js";

const SHARED = "shared-secret-0123456789";
const AUTH = { "x-api-key": SHARED, "content-type": "application/json" };

const config = (env: Record<string, string> = {}): Config =>
  loadConfig({ MARKETING_COMMS_API_KEY: SHARED, MARKETING_COMMS_SCRIPTED: "1", ...env });

const goodBody = {
  brief: "Pitch a joint webinar.",
  facts: { sender: ["We make widgets."], receiver: ["They sell widgets."] },
};

function setup(opts: { env?: Record<string, string>; replies?: (string | Error)[] } = {}) {
  const client = new ScriptedClient(opts.replies ?? [draftJson()]);
  const logs: Record<string, unknown>[] = [];
  const app = createApp({
    config: config(opts.env),
    client,
    logger: { log: (f) => logs.push(f) },
    callerAddress: () => "198.51.100.7",
  });
  const post = (body: unknown, headers: Record<string, string> = AUTH) =>
    app.request("/generate", {
      method: "POST",
      headers,
      body: typeof body === "string" ? body : JSON.stringify(body),
    });
  return { app, client, logs, post };
}

describe("POST /generate", () => {
  it("200 with a contract-valid draft for a valid request", async () => {
    const { post, client } = setup();
    const res = await post(goodBody);
    expect(res.status).toBe(200);
    const json = (await res.json()) as Record<string, unknown>;
    expect(json.status).toBe("ok");
    expect(json.used_fallback).toBe(false);
    expect(json.fallback_fields).toEqual([]);
    expect(json.draft).toMatchObject({ accent_color: "primary" });
    expect(client.requests).toHaveLength(1);
    expect(req(client.requests[0]).prompt).toContain("We make widgets.");
  });

  it("200 with an explicit abstained result, and no draft, when a floor cannot be met", async () => {
    const short = draftJson({ column_left: words(12) });
    const { post } = setup({ replies: [short, short] });
    const res = await post(goodBody);
    expect(res.status).toBe(200);
    const json = (await res.json()) as Record<string, unknown>;
    expect(json.status).toBe("abstained");
    expect(json.fields).toEqual(["column_left"]);
    expect(json).not.toHaveProperty("draft");
  });

  it("reports used_fallback and the fields touched", async () => {
    const bad = draftJson({ headline: words(14, "grow") });
    const { post } = setup({ replies: [bad, bad] });
    const json = (await (await post(goodBody)).json()) as Record<string, unknown>;
    expect(json.used_fallback).toBe(true);
    expect(json.fallback_fields).toEqual(["headline"]);
  });

  it("401 without or with a wrong key, before the body is read or any budget is spent", async () => {
    const { post, client } = setup({ env: { MARKETING_COMMS_RATE_LIMIT_PER_MINUTE: "1" } });
    expect((await post(goodBody, { "content-type": "application/json" })).status).toBe(401);
    expect((await post(goodBody, { ...AUTH, "x-api-key": "wrong-wrong-wrong-wrong" })).status).toBe(
      401,
    );
    // refused calls did not consume the single allowed call
    expect((await post(goodBody)).status).toBe(200);
    expect(client.requests).toHaveLength(1);
  });

  it("413 on a declared length over the cap, without calling the model", async () => {
    const { post, client } = setup({ env: { MARKETING_COMMS_MAX_BODY_BYTES: "200" } });
    const res = await post(JSON.stringify({ ...goodBody, brief: "x".repeat(500) }), {
      ...AUTH,
      "content-length": "5000",
    });
    expect(res.status).toBe(413);
    expect(((await res.json()) as { error: { code: string } }).error.code).toBe(
      "payload_too_large",
    );
    expect(client.requests).toHaveLength(0);
  });

  it("413 when the bytes read exceed the cap and there is no length header", async () => {
    const { app, client } = setup({ env: { MARKETING_COMMS_MAX_BODY_BYTES: "200" } });
    const payload = new TextEncoder().encode(
      JSON.stringify({ ...goodBody, brief: "x".repeat(500) }),
    );
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(payload.subarray(0, 150));
        controller.enqueue(payload.subarray(150));
        controller.close();
      },
    });
    const res = await app.request("/generate", {
      method: "POST",
      headers: AUTH,
      body: stream,
      duplex: "half",
    });
    expect(res.status).toBe(413);
    expect(client.requests).toHaveLength(0);
  });

  it("413 when the header understates the real size (counted bytes, not the header)", async () => {
    const { app, client } = setup({ env: { MARKETING_COMMS_MAX_BODY_BYTES: "200" } });
    const big = JSON.stringify({ ...goodBody, brief: "x".repeat(500) });
    const res = await app.request("/generate", {
      method: "POST",
      headers: { ...AUTH, "content-length": "50" },
      body: big,
    });
    expect(res.status).toBe(413);
    expect(client.requests).toHaveLength(0);
  });

  it("counts bytes, not characters: multibyte text over the byte cap is refused", async () => {
    const { post, client } = setup({ env: { MARKETING_COMMS_MAX_BODY_BYTES: "300" } });
    // 120 chars of 3 bytes each = 360 bytes of brief
    const res = await post({ ...goodBody, brief: "\u20ac".repeat(120) });
    expect(res.status).toBe(413);
    expect(client.requests).toHaveLength(0);
  });

  it.each([
    ["missing brief", { facts: goodBody.facts }],
    ["unknown key (tenant is never read from the body)", { ...goodBody, tenant: "acme" }],
    ["unknown nested key", { ...goodBody, facts: { ...goodBody.facts, extra: [] } }],
    ["facts not arrays", { ...goodBody, facts: { sender: "x", receiver: [] } }],
    ["too many facts", { ...goodBody, facts: { sender: Array(21).fill("f"), receiver: [] } }],
    ["fact too long", { ...goodBody, facts: { sender: ["f".repeat(301)], receiver: [] } }],
    ["brief too long", { ...goodBody, brief: "b".repeat(2001) }],
    ["empty brief", { ...goodBody, brief: "  " }],
    ["bad template id", { ...goodBody, templateId: "../etc/passwd" }],
  ])("422 for %s, with no model call and no echo of the input", async (_name, body) => {
    const { post, client } = setup();
    const res = await post(body);
    expect(res.status).toBe(422);
    const json = (await res.json()) as { error: { code: string; issues?: unknown[] } };
    expect(json.error.code).toBe("invalid_request");
    expect(JSON.stringify(json)).not.toContain("etc/passwd");
    expect(JSON.stringify(json)).not.toContain("acme");
    expect(client.requests).toHaveLength(0);
  });

  it("422 unknown_template for a well-formed id with no file", async () => {
    const { post, client } = setup();
    const res = await post({ ...goodBody, templateId: "nope" });
    expect(res.status).toBe(422);
    expect(((await res.json()) as { error: { code: string } }).error.code).toBe("unknown_template");
    expect(client.requests).toHaveLength(0);
  });

  it("400 for malformed JSON, with a generic message", async () => {
    const { post, client } = setup();
    const res = await post("{not json");
    expect(res.status).toBe(400);
    expect(client.requests).toHaveLength(0);
  });

  it("429 once the per-caller limit is exceeded, with Retry-After", async () => {
    const { post, client } = setup({
      env: { MARKETING_COMMS_RATE_LIMIT_PER_MINUTE: "2" },
      replies: [draftJson(), draftJson(), draftJson()],
    });
    expect((await post(goodBody)).status).toBe(200);
    expect((await post(goodBody)).status).toBe(200);
    const res = await post(goodBody);
    expect(res.status).toBe(429);
    expect(Number(res.headers.get("retry-after"))).toBeGreaterThan(0);
    expect(client.requests).toHaveLength(2);
  });

  it("503 and no model call when the limiter cannot decide (spend limit fails closed)", async () => {
    const client = new ScriptedClient([draftJson()]);
    const app = createApp({
      config: config(),
      client,
      logger: { log: () => undefined },
      limiter: {
        check: () => {
          throw new Error("limiter exploded: internal detail");
        },
      },
    });
    const res = await app.request("/generate", {
      method: "POST",
      headers: AUTH,
      body: JSON.stringify(goodBody),
    });
    expect(res.status).toBe(503);
    expect(await res.text()).not.toContain("internal detail");
    expect(client.requests).toHaveLength(0);
  });

  it("502 with a generic body when the model call fails", async () => {
    const { post } = setup({ replies: [new Error("sk-ant-leak upstream said no")] });
    const res = await post(goodBody);
    expect(res.status).toBe(502);
    const text = await res.text();
    expect(text).not.toContain("sk-ant-leak");
    expect(JSON.parse(text)).toEqual({
      error: { code: "upstream_error", message: expect.any(String) },
    });
  });

  it("500 catch-all with a generic body for anything no route caught", async () => {
    const app = createApp({
      config: config(),
      client: new ScriptedClient([]),
      logger: { log: () => undefined },
      loadTemplate: () => {
        throw new Error("secret path /etc/shadow");
      },
    });
    const res = await app.request("/generate", {
      method: "POST",
      headers: AUTH,
      body: JSON.stringify(goodBody),
    });
    expect(res.status).toBe(500);
    expect(await res.text()).not.toContain("shadow");
  });

  it("never echoes the shared key, in any reply or log line", async () => {
    const { post, logs } = setup({ replies: [draftJson(), new Error(SHARED)] });
    const replies = [
      await post(goodBody),
      await post({ ...goodBody, brief: SHARED + "x".repeat(3000) }),
      await post(goodBody, { ...AUTH, "x-api-key": SHARED + "-wrong" }),
      await post(goodBody),
    ];
    for (const r of replies) {
      expect(await r.text()).not.toContain(SHARED);
    }
    expect(JSON.stringify(logs)).not.toContain(SHARED);
  });
});

describe("GET /healthz and unknown routes", () => {
  it("healthz is public and answers 200", async () => {
    const { app } = setup();
    const res = await app.request("/healthz");
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ status: "ok" });
  });

  it("unknown routes get the one error shape", async () => {
    const { app } = setup();
    const res = await app.request("/nope", { headers: AUTH });
    expect(res.status).toBe(404);
    expect(await res.json()).toEqual({
      error: { code: "not_found", message: expect.any(String) },
    });
  });
});

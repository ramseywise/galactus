import { describe, expect, it } from "vitest";
import { generate, buildDraftPrompt, buildRepairPrompt } from "../generate.js";
import { ScriptedClient } from "../model/scripted.js";
import { validate } from "../validator.js";
import { req, draftJson, facts, template, validDraft, words } from "./testkit.js";

const base = () => ({ template: template(), brief: "Pitch a joint webinar.", facts });

describe("generate", () => {
  it("passes on the first try with one model call", async () => {
    const client = new ScriptedClient([draftJson()]);
    const r = await generate({ ...base(), client });
    expect(r.status).toBe("ok");
    if (r.status !== "ok") {
      return;
    }
    expect(r.firstPassValid).toBe(true);
    expect(r.repaired).toBe(false);
    expect(r.usedFallback).toBe(false);
    expect(client.requests).toHaveLength(1);
  });

  it("repairs once, forwarding the code-computed hints verbatim", async () => {
    const client = new ScriptedClient([draftJson({ headline: words(14, "grow") }), draftJson()]);
    const r = await generate({ ...base(), client });
    expect(r.status).toBe("ok");
    if (r.status !== "ok") {
      return;
    }
    expect(r.firstPassValid).toBe(false);
    expect(r.repaired).toBe(true);
    expect(r.usedFallback).toBe(false);
    expect(client.requests).toHaveLength(2);
    expect(req(client.requests[1]).prompt).toContain(
      "Shorten 'headline' from 14 to at most 9 words.",
    );
  });

  it("falls back after one failed repair (never a second repair)", async () => {
    const bad = draftJson({ headline: words(14, "grow") });
    const client = new ScriptedClient([bad, bad]);
    const r = await generate({ ...base(), client });
    expect(client.requests).toHaveLength(2);
    expect(r.status).toBe("ok");
    if (r.status !== "ok") {
      return;
    }
    expect(r.usedFallback).toBe(true);
    expect(r.fallbackFields).toEqual(["headline"]);
    expect(validate(r.draft, template())).toEqual([]);
  });

  it("abstains when a floor violation cannot be repaired, and returns no draft", async () => {
    const short = draftJson({ column_left: words(12) });
    const client = new ScriptedClient([short, short]);
    const r = await generate({ ...base(), client });
    expect(r.status).toBe("abstained");
    if (r.status !== "abstained") {
      return;
    }
    expect(r.fields).toEqual(["column_left"]);
    expect(r).not.toHaveProperty("draft");
  });

  it("treats a non-JSON reply as a repairable failure, then abstains on all fields", async () => {
    const client = new ScriptedClient(["I cannot do that", "still prose"]);
    const r = await generate({ ...base(), client });
    expect(client.requests).toHaveLength(2);
    expect(r.status).toBe("abstained");
    if (r.status !== "abstained") {
      return;
    }
    expect(r.fields).toEqual(template().fields.map((f) => f.name));
  });

  it("recovers when only the repair reply is parseable", async () => {
    const client = new ScriptedClient(["not json", draftJson()]);
    const r = await generate({ ...base(), client });
    expect(r.status).toBe("ok");
  });

  it("accepts a reply wrapped in a code fence", async () => {
    const client = new ScriptedClient(["```json\n" + draftJson() + "\n```"]);
    const r = await generate({ ...base(), client });
    expect(r.status).toBe("ok");
  });

  it("lets a model failure propagate rather than inventing a draft", async () => {
    const client = new ScriptedClient([new Error("upstream down")]);
    await expect(generate({ ...base(), client })).rejects.toThrow("upstream down");
  });

  it("passes the timeout and token budget to the client", async () => {
    const client = new ScriptedClient([draftJson()]);
    await generate({ ...base(), client, timeoutMs: 1234, maxTokens: 555 });
    expect(client.requests[0]).toMatchObject({ timeoutMs: 1234, maxTokens: 555 });
  });

  it("logs stage, attempt, violationCount and latencyMs, and no draft text", async () => {
    const lines: Record<string, unknown>[] = [];
    const client = new ScriptedClient([draftJson({ headline: words(14, "grow") }), draftJson()]);
    await generate({ ...base(), client, logger: { log: (f) => lines.push(f) } });
    expect(lines.map((l) => l.stage)).toEqual(["draft", "repair"]);
    expect(lines[0]).toMatchObject({ attempt: 0, violationCount: 1 });
    expect(lines[1]).toMatchObject({ attempt: 1, violationCount: 0 });
    for (const l of lines) {
      expect(typeof l.latencyMs).toBe("number");
      expect(JSON.stringify(l)).not.toContain("grow");
    }
  });
});

describe("prompts: code computes the numbers, the model is never asked to count", () => {
  it("carries every limit as a number and has no counting instruction", () => {
    const t = template();
    const p = buildDraftPrompt(t, "brief text", facts);
    for (const n of ["9", "70", "18", "130", "60", "95", "620", "22", "150", "12", "80"]) {
      expect(p).toContain(n);
    }
    expect(p).not.toMatch(/\bcount/i);
    expect(p).toContain("## Sender");
    expect(p).toContain("## Receiver");
    expect(p).toContain("Sender makes widgets.");
  });

  it("repair prompt forwards hints and the previous draft, still without counting asks", () => {
    const t = template();
    const draft = { ...validDraft(), headline: words(14, "grow") };
    const violations = validate(draft, t);
    const p = buildRepairPrompt(t, draft, violations);
    expect(p).toContain(req(violations[0]).repairHint);
    expect(p).toContain("grow grow");
    expect(p).not.toMatch(/\bcount/i);
  });
});

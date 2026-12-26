import { describe, expect, it } from "vitest";
import { req } from "./testkit.js";
import { createLogger } from "../logger.js";

describe("createLogger", () => {
  it("writes one JSON line per call", () => {
    const out: string[] = [];
    createLogger((l) => out.push(l)).log({ stage: "draft", attempt: 0 });
    expect(out).toHaveLength(1);
    expect(req(out[0]).endsWith("\n")).toBe(true);
    expect(JSON.parse(req(out[0]))).toMatchObject({ stage: "draft", attempt: 0 });
  });

  it("redacts secret-named fields at any depth, case-insensitively", () => {
    const out: string[] = [];
    createLogger((l) => out.push(l)).log({
      stage: "x",
      apiKey: "S1",
      headers: { Authorization: "S2", "X-API-Key": "S3", ok: "visible" },
      list: [{ token: "S4" }],
    });
    const line = req(out[0]);
    for (const s of ["S1", "S2", "S3", "S4"]) {
      expect(line).not.toContain(s);
    }
    expect(line).toContain("visible");
    expect(line).toContain("[redacted]");
  });

  it("does not throw on a circular field", () => {
    const o: Record<string, unknown> = { a: 1 };
    o.self = o;
    expect(() => createLogger(() => undefined).log(o)).not.toThrow();
  });
});

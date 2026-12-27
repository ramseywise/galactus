import { execFileSync, spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { formatReport, main, parseCases, runCases, scriptFor } from "../run.js";

const ROOT = fileURLToPath(new URL("../../", import.meta.url));
const casesText = readFileSync(`${ROOT}evals/cases.jsonl`, "utf-8");

const capture = async (argv: string[]) => {
  let out = "";
  let err = "";
  const code = await main(
    argv,
    (s) => (out += s),
    (s) => (err += s),
  );
  return { code, out, err };
};

describe("eval cases", () => {
  it("parse, have unique ids, and cover every behaviour", () => {
    const cases = parseCases(casesText);
    expect(cases.length).toBeGreaterThanOrEqual(12);
    expect(new Set(cases.map((c) => c.case_id)).size).toBe(cases.length);
    expect(new Set(cases.map((c) => c.behavior)).size).toBe(5);
  });

  it("reuse the Python run's case ids (comparison)", () => {
    const py = readFileSync(`${ROOT}../marketing-comms/evals/cases.jsonl`, "utf-8")
      .split("\n")
      .filter(Boolean)
      .map((l) => (JSON.parse(l) as { case_id: string }).case_id);
    const ts = new Set(parseCases(casesText).map((c) => c.case_id));
    for (const id of py) {
      expect(ts.has(id)).toBe(true);
    }
  });
});

describe("dry run", () => {
  it("every case lands on its expected outcome, with all four outcomes present", async () => {
    const report = await runCases(parseCases(casesText));
    expect(report.mismatches).toEqual([]);
    for (const k of ["first_pass", "repaired", "fallback", "abstained"] as const) {
      expect(report.counts[k]).toBeGreaterThan(0);
    }
  });

  it("is deterministic across two runs", async () => {
    const a = await capture(["--dry-run"]);
    const b = await capture(["--dry-run"]);
    expect(a.code).toBe(0);
    expect(a.out).toBe(b.out);
    expect(a.out).toContain("first_pass:");
    expect(a.out).toContain("abstained:");
  });

  it("exits non-zero and names the mismatch when an expectation is wrong", async () => {
    const wrong = parseCases(casesText)
      .slice(0, 1)
      .map((c) => ({ ...c, expect: "abstained" as const }));
    const report = await runCases(wrong);
    expect(report.mismatches).toHaveLength(1);
    expect(formatReport(report)).toContain("expected abstained");
  });

  it("scripts a model that never answers with more than two replies", () => {
    for (const b of [
      "clean",
      "repair",
      "fallback",
      "abstain_floor",
      "abstain_unparseable",
    ] as const) {
      expect(scriptFor(b).length).toBeLessThanOrEqual(2);
    }
  });
});

describe("no flag", () => {
  it("refuses with the U3 message and a non-zero code", async () => {
    const r = await capture([]);
    expect(r.code).toBe(1);
    expect(r.err).toContain("live eval needs an explicit decision (U3)");
    expect(r.out).toBe("");
  });

  it("the harness never imports the Anthropic adapter, so no key is read", () => {
    const src = readFileSync(`${ROOT}evals/run.ts`, "utf-8");
    expect(src).not.toMatch(/model\/anthropic/);
    expect(src).not.toMatch(/@anthropic-ai\/sdk/);
  });

  it("as a process: no flag exits 1; --dry-run exits 0 with no ANTHROPIC_API_KEY", () => {
    const env = { ...process.env };
    delete env.ANTHROPIC_API_KEY;
    const tsx = `${ROOT}node_modules/.bin/tsx`;
    const bad = spawnSync(tsx, ["evals/run.ts"], { cwd: ROOT, env, encoding: "utf-8" });
    expect(bad.status).toBe(1);
    const good = execFileSync(tsx, ["evals/run.ts", "--dry-run"], {
      cwd: ROOT,
      env,
      encoding: "utf-8",
    });
    expect(good).toContain("mismatches: 0");
  }, 30_000);
});

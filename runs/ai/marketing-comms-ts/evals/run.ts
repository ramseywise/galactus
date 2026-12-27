// Dry-run eval harness. Decision U3: no model call, ever, from this file. The model is a
// ScriptedClient answering from a per-case `behavior`, so this measures the generate-validate-
// repair-fallback loop (does it classify, repair, truncate and abstain as designed), NOT the
// quality of any real model's copy. This file does not import the Anthropic adapter; a test
// pins that, so the paid path cannot be reached by accident.
//
//   npm run eval -- --dry-run
import { readFileSync } from "node:fs";
import { fileURLToPath, pathToFileURL } from "node:url";
import { z } from "zod";
import { loadTemplate } from "../src/contract.js";
import { generate } from "../src/generate.js";
import { ScriptedClient } from "../src/model/scripted.js";

const BEHAVIORS = ["clean", "repair", "fallback", "abstain_floor", "abstain_unparseable"] as const;
const OUTCOMES = ["first_pass", "repaired", "fallback", "abstained"] as const;
export type Outcome = (typeof OUTCOMES)[number];

export const caseSchema = z.object({
  case_id: z.string().min(1),
  prompt: z.string(),
  difficulty: z.string(),
  notes: z.string(),
  sender_facts: z.array(z.string()),
  receiver_facts: z.array(z.string()),
  behavior: z.enum(BEHAVIORS),
  expect: z.enum(OUTCOMES),
});
export type EvalCase = z.infer<typeof caseSchema>;

const words = (word: string, n: number): string => Array.from({ length: n }, () => word).join(" ");

/** A reply that satisfies every limit of `two_column_brief`. */
function validReply(): Record<string, string> {
  return {
    headline: "Meridian and Calder join forces",
    subheadline: "A shared network for enterprise shippers",
    column_left: words("network", 64),
    column_right: words("routing", 64),
    pull_quote: "Faster lanes for every shipper",
    cta: "Talk to our team",
    hero_image: "{{hero_image}}",
    sender_logo: "{{sender_logo}}",
    accent_color: "accent",
  };
}

/** The replies the scripted model gives for a behaviour, in call order (draft, then repair). */
export function scriptFor(behavior: EvalCase["behavior"]): string[] {
  const ok = JSON.stringify(validReply());
  const bad = (patch: Record<string, string>): string =>
    JSON.stringify({ ...validReply(), ...patch });
  switch (behavior) {
    case "clean":
      return [ok];
    case "repair":
      return [bad({ headline: words("expansive", 14) }), ok];
    case "fallback": {
      const long = bad({ subheadline: words("detailed", 25) });
      return [long, long];
    }
    case "abstain_floor": {
      const short = bad({ column_left: words("short", 20) });
      return [short, short];
    }
    case "abstain_unparseable":
      return ["I cannot produce that brief.", "Sorry, still no JSON."];
  }
}

export interface CaseResult {
  case_id: string;
  expected: Outcome;
  actual: Outcome;
}

export interface Report {
  results: CaseResult[];
  counts: Record<Outcome, number>;
  mismatches: CaseResult[];
}

export function parseCases(jsonl: string): EvalCase[] {
  return jsonl
    .split("\n")
    .filter((l) => l.trim() !== "")
    .map((l) => caseSchema.parse(JSON.parse(l)));
}

export async function runCases(cases: EvalCase[]): Promise<Report> {
  const template = loadTemplate("two_column_brief");
  const results: CaseResult[] = [];
  for (const c of cases) {
    const client = new ScriptedClient(scriptFor(c.behavior));
    const r = await generate({
      client,
      template,
      brief: c.prompt,
      facts: { sender: c.sender_facts, receiver: c.receiver_facts },
    });
    let actual: Outcome;
    if (r.status === "abstained") {
      actual = "abstained";
    } else if (r.firstPassValid) {
      actual = "first_pass";
    } else if (r.repaired) {
      actual = "repaired";
    } else {
      actual = "fallback";
    }
    results.push({ case_id: c.case_id, expected: c.expect, actual });
  }
  const counts: Record<Outcome, number> = { first_pass: 0, repaired: 0, fallback: 0, abstained: 0 };
  for (const r of results) {
    counts[r.actual] += 1;
  }
  return { results, counts, mismatches: results.filter((r) => r.expected !== r.actual) };
}

export function formatReport(report: Report): string {
  const n = report.results.length;
  const rate = (k: Outcome): string => `${((report.counts[k] / n) * 100).toFixed(1)}%`;
  const lines = [
    "dry run: scripted model, no API call; measures the loop, not model quality",
    ...report.results.map(
      (r) =>
        `${r.case_id}: ${r.actual}${r.actual === r.expected ? "" : ` (expected ${r.expected})`}`,
    ),
    `cases: ${n}`,
    ...OUTCOMES.map((k) => `${k}: ${report.counts[k]} (${rate(k)})`),
    `mismatches: ${report.mismatches.length}`,
  ];
  return `${lines.join("\n")}\n`;
}

const CASES_PATH = fileURLToPath(new URL("./cases.jsonl", import.meta.url));

/** Returns the process exit code. Anything but an explicit `--dry-run` refuses. */
export async function main(
  argv: string[],
  out: (s: string) => void,
  err: (s: string) => void,
): Promise<number> {
  if (!argv.includes("--dry-run")) {
    err("live eval needs an explicit decision (U3); only --dry-run is supported\n");
    return 1;
  }
  const report = await runCases(parseCases(readFileSync(CASES_PATH, "utf-8")));
  out(formatReport(report));
  return report.mismatches.length === 0 ? 0 : 1;
}

if (process.argv[1] !== undefined && import.meta.url === pathToFileURL(process.argv[1]).href) {
  process.exitCode = await main(
    process.argv.slice(2),
    (s) => process.stdout.write(s),
    (s) => process.stderr.write(s),
  );
}

// Generate-validate-repair-fallback. The model proposes; `validate` disposes (CLAUDE.md contract 1).
//
//   draft -> validate -+-> ok
//        ^             | violations, budget left
//        +-- repair <--+   (exactly ONE attempt, design D1)
//                      | violations, budget spent
//                      v
//                  fallback (truncate/reset, never pad) -> ok(used_fallback) | abstained
//
// The terminal result is a union: `ok | abstained`. Abstaining is a legitimate end state, and no
// invalid draft is ever returned.
import { z } from "zod";
import type { LayoutTemplate } from "./contract.js";
import { applyFallback } from "./fallback.js";
import { silentLogger, type Logger } from "./logger.js";
import type { ModelClient } from "./model/client.js";
import { validate, type Violation } from "./validator.js";

export interface Facts {
  sender: string[];
  receiver: string[];
}

export type GenerateResult =
  | {
      status: "ok";
      draft: Record<string, string>;
      firstPassValid: boolean;
      repaired: boolean;
      usedFallback: boolean;
      fallbackFields: string[];
    }
  | { status: "abstained"; fields: string[]; violations: Violation[] };

export interface GenerateInput {
  client: ModelClient;
  template: LayoutTemplate;
  brief: string;
  facts: Facts;
  logger?: Logger;
  timeoutMs?: number;
  maxTokens?: number;
}

/** Single source for the model-call defaults; `config.ts` imports these. */
export const DEFAULT_TIMEOUT_MS = 30_000;
export const DEFAULT_MAX_TOKENS = 2_000;

const SYSTEM =
  "You write marketing copy as a single JSON object whose keys are exactly the template fields. " +
  "Reply with the JSON object only, no prose and no code fence. Every factual claim must come " +
  "from the supplied facts; do not invent facts.";

const replySchema = z.record(z.string(), z.string());

function limitsOf(field: LayoutTemplate["fields"][number]): string {
  if (field.kind === "image_placeholder") {
    return `a placeholder token exactly like {{${field.name}}}`;
  }
  if (field.kind === "color_ref") {
    return "";
  }
  const parts: string[] = [];
  if (field.min_words !== undefined) {
    parts.push(`at least ${field.min_words} words`);
  }
  if (field.max_words !== undefined) {
    parts.push(`at most ${field.max_words} words`);
  }
  if (field.max_chars !== undefined) {
    parts.push(`at most ${field.max_chars} characters`);
  }
  return parts.join(", ");
}

function fieldSpecs(template: LayoutTemplate): string {
  const colors = Object.keys(template.theme_colors).sort().join(", ");
  return template.fields
    .map((f) => {
      const limits = f.kind === "color_ref" ? `one of: ${colors}` : limitsOf(f);
      const desc = f.description ? ` (${f.description})` : "";
      return `- ${f.name} [${f.kind}]: ${limits}${desc}`;
    })
    .join("\n");
}

/** The limits go in as numbers. The model is never asked to count anything (code does that). */
export function buildDraftPrompt(template: LayoutTemplate, brief: string, facts: Facts): string {
  const list = (xs: string[]): string =>
    xs.length ? xs.map((x) => `- ${x}`).join("\n") : "- (none)";
  return [
    `Fill the "${template.template_id}" layout. Fields and limits:`,
    fieldSpecs(template),
    "",
    "## Brief",
    brief,
    "",
    "## Sender",
    list(facts.sender),
    "",
    "## Receiver",
    list(facts.receiver),
  ].join("\n");
}

/** Violations and their hints were computed by `validate`; they are forwarded, never re-derived. */
export function buildRepairPrompt(
  template: LayoutTemplate,
  previous: Record<string, string>,
  violations: Violation[],
): string {
  return [
    `Your previous reply for the "${template.template_id}" layout broke these limits:`,
    ...violations.map((v) => `- ${v.repairHint}`),
    "",
    "Previous reply:",
    JSON.stringify(previous),
    "",
    "Return the corrected JSON object with every field, changing only what is needed.",
  ].join("\n");
}

function parseReply(text: string): Record<string, string> | undefined {
  const start = text.indexOf("{");
  const end = text.lastIndexOf("}");
  if (start === -1 || end <= start) {
    return undefined;
  }
  try {
    const parsed = replySchema.safeParse(JSON.parse(text.slice(start, end + 1)));
    return parsed.success ? parsed.data : undefined;
  } catch {
    return undefined;
  }
}

const SHAPE_VIOLATION: Violation = {
  field: "(reply)",
  constraint: "required",
  repairHint: "The reply was not a single JSON object whose values are all strings.",
};

export async function generate(input: GenerateInput): Promise<GenerateResult> {
  const { client, template, brief, facts } = input;
  const logger = input.logger ?? silentLogger;
  const timeoutMs = input.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  const maxTokens = input.maxTokens ?? DEFAULT_MAX_TOKENS;

  const attempt = async (
    stage: "draft" | "repair",
    n: number,
    prompt: string,
  ): Promise<{ draft: Record<string, string> | undefined; violations: Violation[] }> => {
    const t0 = Date.now();
    const { text } = await client.complete({ system: SYSTEM, prompt, maxTokens, timeoutMs });
    const draft = parseReply(text);
    const violations = draft === undefined ? [SHAPE_VIOLATION] : validate(draft, template);
    logger.log({
      stage,
      attempt: n,
      violationCount: violations.length,
      latencyMs: Date.now() - t0,
    });
    return { draft, violations };
  };

  const first = await attempt("draft", 0, buildDraftPrompt(template, brief, facts));
  if (first.draft !== undefined && first.violations.length === 0) {
    return {
      status: "ok",
      draft: first.draft,
      firstPassValid: true,
      repaired: false,
      usedFallback: false,
      fallbackFields: [],
    };
  }

  const repairPrompt =
    first.draft === undefined
      ? `${buildDraftPrompt(template, brief, facts)}\n\n${SHAPE_VIOLATION.repairHint}`
      : buildRepairPrompt(template, first.draft, first.violations);
  const second = await attempt("repair", 1, repairPrompt);
  if (second.draft !== undefined && second.violations.length === 0) {
    return {
      status: "ok",
      draft: second.draft,
      firstPassValid: false,
      repaired: true,
      usedFallback: false,
      fallbackFields: [],
    };
  }

  const best = second.draft ?? first.draft;
  if (best === undefined) {
    // No parseable draft at all: nothing to truncate, and nothing is invented.
    return {
      status: "abstained",
      fields: template.fields.map((f) => f.name),
      violations: second.violations,
    };
  }
  const fb = applyFallback(best, template);
  if (fb.abstainedFields.length > 0) {
    return {
      status: "abstained",
      fields: fb.abstainedFields,
      violations: validate(fb.draft, template),
    };
  }
  return {
    status: "ok",
    draft: fb.draft,
    firstPassValid: false,
    repaired: false,
    usedFallback: true,
    fallbackFields: fb.fallbackFields,
  };
}

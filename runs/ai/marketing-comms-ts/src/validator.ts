// The deterministic layout-contract validator. Pure: no I/O, no model.
// Mirrors runs/ai/marketing-comms/src/guardrails/validator.py. Reports every violation in one
// pass, because the repair attempt needs the full set in a single round trip.
import { countWords, type FieldConstraint, type LayoutTemplate } from "./contract.js";

export type ConstraintName =
  | "required"
  | "max_words"
  | "min_words"
  | "max_chars"
  | "unknown_field"
  | "color_ref"
  | "image_placeholder";

export interface Violation {
  field: string;
  constraint: ConstraintName;
  repairHint: string;
  actual?: number | string;
  limit?: number | string;
}

export const PLACEHOLDER_RE = /^\{\{[a-z0-9_]+\}\}$/;
const HEX_LITERAL_RE = /^#?[0-9a-fA-F]{3,8}$/;

type TextField = Extract<FieldConstraint, { kind: "text" }>;

export function validate(draft: Record<string, string>, template: LayoutTemplate): Violation[] {
  const violations: Violation[] = [];
  for (const field of template.fields) {
    const value = draft[field.name];
    if (value === undefined) {
      violations.push({
        field: field.name,
        constraint: "required",
        repairHint: `Field '${field.name}' is missing and must be provided.`,
      });
      continue;
    }
    switch (field.kind) {
      case "text":
        violations.push(...checkText(field, value));
        break;
      case "image_placeholder":
        violations.push(...checkImagePlaceholder(field.name, value));
        break;
      case "color_ref":
        violations.push(...checkColorRef(field.name, value, template));
        break;
    }
  }
  violations.push(...checkUnknownFields(draft, template));
  return violations;
}

export const isValid = (draft: Record<string, string>, template: LayoutTemplate): boolean =>
  validate(draft, template).length === 0;

function checkText(field: TextField, value: string): Violation[] {
  const { name } = field;
  const out: Violation[] = [];
  const words = countWords(value);
  if (field.max_words !== undefined && words > field.max_words) {
    out.push({
      field: name,
      constraint: "max_words",
      actual: words,
      limit: field.max_words,
      repairHint: `Shorten '${name}' from ${words} to at most ${field.max_words} words.`,
    });
  }
  if (field.min_words !== undefined && words < field.min_words) {
    out.push({
      field: name,
      constraint: "min_words",
      actual: words,
      limit: field.min_words,
      repairHint:
        `Expand '${name}' from ${words} to at least ${field.min_words} words; ` +
        `short text leaves awkward whitespace in the layout.`,
    });
  }
  // Python counts code points (len(str)); .length counts UTF-16 units, so spread.
  const chars = [...value].length;
  if (field.max_chars !== undefined && chars > field.max_chars) {
    out.push({
      field: name,
      constraint: "max_chars",
      actual: chars,
      limit: field.max_chars,
      repairHint: `Shorten '${name}' from ${chars} to at most ${field.max_chars} characters.`,
    });
  }
  return out;
}

function checkImagePlaceholder(name: string, value: string): Violation[] {
  if (PLACEHOLDER_RE.test(value)) {
    return [];
  }
  return [
    {
      field: name,
      constraint: "image_placeholder",
      actual: value,
      limit: "{{snake_case_token}}",
      repairHint:
        `Field '${name}' must be a placeholder token like '{{${name}}}', not a URL, path, ` +
        `or description. Images are supplied by the layout engine, not the model.`,
    },
  ];
}

function checkColorRef(name: string, value: string, template: LayoutTemplate): Violation[] {
  if (Object.hasOwn(template.theme_colors, value)) {
    return [];
  }
  const known = Object.keys(template.theme_colors).sort().join(", ");
  const hint = HEX_LITERAL_RE.test(value)
    ? `Field '${name}' must name a theme color, not a literal value like '${value}'. Choose one of: ${known}.`
    : `Field '${name}' must be one of the theme colors: ${known}.`;
  return [{ field: name, constraint: "color_ref", actual: value, limit: known, repairHint: hint }];
}

function checkUnknownFields(draft: Record<string, string>, template: LayoutTemplate): Violation[] {
  const known = new Set(template.fields.map((f) => f.name));
  return Object.keys(draft)
    .filter((k) => !known.has(k))
    .sort()
    .map((name) => ({
      field: name,
      constraint: "unknown_field" as const,
      actual: name,
      repairHint: `Field '${name}' is not part of the '${template.template_id}' template and must be removed.`,
    }));
}

// The layout contract: what a template is, and how one is loaded.
// Mirrors runs/ai/marketing-comms/src/models.py (FieldConstraint, LayoutTemplate).
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { z } from "zod";

/** One definition of "a word", used by the validator, the fallback and the prompt builder. */
export const countWords = (s: string): number => s.split(/\s+/u).filter(Boolean).length;

const HEX_COLOR = /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/;

const limits = {
  max_words: z.number().int().positive().optional(),
  min_words: z.number().int().positive().optional(),
  max_chars: z.number().int().positive().optional(),
};

const fieldBase = {
  name: z.string().refine((v) => v.trim().length > 0, "field name must not be blank"),
  description: z.string().default(""),
};

// Discriminated on `kind`: a fourth kind is one more arm here plus one check in validator.ts.
const textField = z.strictObject({ ...fieldBase, kind: z.literal("text"), ...limits });
const imageField = z.strictObject({ ...fieldBase, kind: z.literal("image_placeholder") });
const colorField = z.strictObject({ ...fieldBase, kind: z.literal("color_ref") });

export const fieldConstraintSchema = z
  .discriminatedUnion("kind", [textField, imageField, colorField])
  .superRefine((f, ctx) => {
    if (f.kind !== "text") {
      return;
    }
    const { min_words: min, max_words: max, max_chars: chars } = f;
    if (min !== undefined && max !== undefined && min > max) {
      ctx.addIssue({
        code: "custom",
        message: `field '${f.name}': min_words (${min}) exceeds max_words (${max})`,
      });
    }
    // min words need at least min letters plus min-1 separators: a floor that cannot fit
    // inside the char ceiling would fail every request, so reject it at load.
    if (min !== undefined && chars !== undefined && 2 * min - 1 > chars) {
      ctx.addIssue({
        code: "custom",
        message: `field '${f.name}': min_words (${min}) cannot fit in max_chars (${chars})`,
      });
    }
  });

export const templateSchema = z
  .strictObject({
    template_id: z.string().regex(/^[a-z0-9_]+$/),
    description: z.string().default(""),
    fields: z.array(fieldConstraintSchema).min(1, "template must declare at least one field"),
    theme_colors: z.record(
      z.string(),
      z.string().regex(HEX_COLOR, "theme colors must be hex (#rgb or #rrggbb)"),
    ),
  })
  .superRefine((t, ctx) => {
    const names = t.fields.map((f) => f.name);
    const dupes = [...new Set(names.filter((n, i) => names.indexOf(n) !== i))];
    if (dupes.length > 0) {
      ctx.addIssue({ code: "custom", message: `duplicate field names: ${dupes.join(", ")}` });
    }
  });

export type FieldConstraint = z.infer<typeof fieldConstraintSchema>;
export type LayoutTemplate = z.infer<typeof templateSchema>;

const TEMPLATE_ID = /^[a-z0-9_]+$/;
const DEFAULT_DIR = fileURLToPath(new URL("../templates/", import.meta.url));

/**
 * Load and validate a template by bare id. The id is gated before it reaches a path, so
 * `../x` and `a/b` never touch the filesystem. Throws on a bad id, a missing file, or a
 * template that fails the schema.
 */
export function loadTemplate(templateId: string, dir: string = DEFAULT_DIR): LayoutTemplate {
  if (!TEMPLATE_ID.test(templateId)) {
    throw new Error(`invalid template id: ${JSON.stringify(templateId)}`);
  }
  const raw: unknown = JSON.parse(readFileSync(`${dir}${templateId}.json`, "utf-8"));
  const template = templateSchema.parse(raw);
  if (template.template_id !== templateId) {
    throw new Error(`template file ${templateId}.json declares id ${template.template_id}`);
  }
  return template;
}

// The deterministic fallback (design D2, D3). It truncates and resets; it NEVER pads or invents.
// The Python run pads to the word floor so its fallback cannot fail; this one can, and the honest
// outcome then is `abstained` (CLAUDE.md contract 5), reported by field.
import { countWords, type LayoutTemplate } from "./contract.js";
import { PLACEHOLDER_RE, validate } from "./validator.js";

export interface FallbackResult {
  /**
   * The best-effort draft. Valid exactly when `abstainedFields` is empty; callers must not
   * surface it otherwise.
   */
  draft: Record<string, string>;
  /** Fields the fallback changed (or dropped). */
  fallbackFields: string[];
  /** Fields still violating after the fallback, so no honest valid draft exists. */
  abstainedFields: string[];
}

/** Keep leading words while both the word and the character ceiling hold. */
function truncate(value: string, maxWords?: number, maxChars?: number): string {
  let words = value.split(/\s+/u).filter(Boolean);
  if (maxWords !== undefined && words.length > maxWords) {
    words = words.slice(0, maxWords);
  }
  if (maxChars !== undefined) {
    while (words.length > 0 && [...words.join(" ")].length > maxChars) {
      words.pop();
    }
  }
  return words.join(" ");
}

export function applyFallback(
  draft: Record<string, string>,
  template: LayoutTemplate,
): FallbackResult {
  const out: Record<string, string> = {};
  const touched = new Set<string>();
  const violating = new Set(validate(draft, template).map((v) => v.field));
  const known = new Set(template.fields.map((f) => f.name));

  for (const field of template.fields) {
    const value = draft[field.name];
    if (value === undefined) {
      // A missing text field is not invented. Placeholders and colours are mechanical (D3).
      if (field.kind === "image_placeholder") {
        out[field.name] = `{{${field.name}}}`;
        touched.add(field.name);
      } else if (field.kind === "color_ref") {
        const first = Object.keys(template.theme_colors)[0];
        if (first !== undefined) {
          out[field.name] = first;
          touched.add(field.name);
        }
      }
      continue;
    }
    if (!violating.has(field.name)) {
      out[field.name] = value;
      continue;
    }
    if (field.kind === "text") {
      const t = truncate(value, field.max_words, field.max_chars);
      // Truncating cannot raise a word count, so a floor violation survives the pass and shows
      // up in the re-validation below as an abstained field.
      out[field.name] = t;
      if (t !== value) {
        touched.add(field.name);
      }
    } else if (field.kind === "image_placeholder") {
      out[field.name] = PLACEHOLDER_RE.test(value) ? value : `{{${field.name}}}`;
      touched.add(field.name);
    } else {
      const first = Object.keys(template.theme_colors)[0];
      out[field.name] = first ?? value;
      if (first !== undefined) {
        touched.add(field.name);
      }
    }
  }

  for (const k of Object.keys(draft)) {
    if (!known.has(k)) {
      touched.add(k); // dropped
    }
  }

  const abstained = [...new Set(validate(out, template).map((v) => v.field))];
  // A text field that was cut to nothing from real text is reported, not passed as empty.
  for (const f of template.fields) {
    const orig = draft[f.name];
    if (
      f.kind === "text" &&
      orig !== undefined &&
      countWords(orig) > 0 &&
      countWords(out[f.name] ?? "") === 0
    ) {
      if (!abstained.includes(f.name)) {
        abstained.push(f.name);
      }
    }
  }
  const order = template.fields.map((f) => f.name);
  abstained.sort((a, b) => order.indexOf(a) - order.indexOf(b));
  return {
    draft: out,
    fallbackFields: [...touched].filter((k) => !abstained.includes(k)),
    abstainedFields: abstained,
  };
}

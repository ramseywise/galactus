import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { countWords, fieldConstraintSchema, loadTemplate, templateSchema } from "../contract.js";

const here = (rel: string): string => fileURLToPath(new URL(rel, import.meta.url));

describe("shipped template", () => {
  it("loads and has the nine fields", () => {
    const t = loadTemplate("two_column_brief");
    expect(t.fields.map((f) => f.name)).toEqual([
      "headline",
      "subheadline",
      "column_left",
      "column_right",
      "pull_quote",
      "cta",
      "hero_image",
      "sender_logo",
      "accent_color",
    ]);
    expect(Object.keys(t.theme_colors).sort()).toEqual([
      "accent",
      "ink",
      "neutral",
      "primary",
      "secondary",
    ]);
  });

  it("is byte-identical to the Python reference template", () => {
    const ts = readFileSync(here("../../templates/two_column_brief.json"));
    const py = readFileSync(here("../../../marketing-comms/templates/two_column_brief.json"));
    expect(ts.equals(py)).toBe(true);
  });
});

describe("field schema", () => {
  const text = { name: "x", kind: "text" } as const;

  it("rejects min_words above max_words", () => {
    const r = fieldConstraintSchema.safeParse({ ...text, min_words: 10, max_words: 5 });
    expect(r.success).toBe(false);
  });

  it("accepts min_words equal to max_words", () => {
    expect(fieldConstraintSchema.safeParse({ ...text, min_words: 5, max_words: 5 }).success).toBe(
      true,
    );
  });

  it("rejects a word floor that cannot fit in the char ceiling", () => {
    // 10 words need at least 19 characters
    expect(fieldConstraintSchema.safeParse({ ...text, min_words: 10, max_chars: 18 }).success).toBe(
      false,
    );
    expect(fieldConstraintSchema.safeParse({ ...text, min_words: 10, max_chars: 19 }).success).toBe(
      true,
    );
  });

  it("rejects a blank name, an unknown kind and an unknown key", () => {
    expect(fieldConstraintSchema.safeParse({ name: "  ", kind: "text" }).success).toBe(false);
    expect(fieldConstraintSchema.safeParse({ name: "x", kind: "video" }).success).toBe(false);
    expect(fieldConstraintSchema.safeParse({ ...text, extra: 1 }).success).toBe(false);
  });

  it("rejects word limits on a non-text kind", () => {
    expect(
      fieldConstraintSchema.safeParse({ name: "x", kind: "color_ref", max_words: 3 }).success,
    ).toBe(false);
  });
});

describe("template schema", () => {
  const base = {
    template_id: "t",
    fields: [{ name: "a", kind: "text" }],
    theme_colors: { primary: "#fff" },
  };

  it("accepts a minimal template", () => {
    expect(templateSchema.safeParse(base).success).toBe(true);
  });

  it("rejects no fields, duplicate names and non-hex colors", () => {
    expect(templateSchema.safeParse({ ...base, fields: [] }).success).toBe(false);
    const dup = { ...base, fields: [base.fields[0], base.fields[0]] };
    expect(templateSchema.safeParse(dup).success).toBe(false);
    expect(templateSchema.safeParse({ ...base, theme_colors: { primary: "red" } }).success).toBe(
      false,
    );
  });

  it("rejects an unknown top-level key", () => {
    expect(templateSchema.safeParse({ ...base, surprise: true }).success).toBe(false);
  });
});

describe("loadTemplate", () => {
  it.each(["../x", "a/b", "A", "", "a.b", "x\0y"])("refuses id %j before touching a path", (id) => {
    expect(() => loadTemplate(id)).toThrow(/invalid template id/);
  });

  it("throws on a missing template", () => {
    expect(() => loadTemplate("no_such_template")).toThrow();
  });

  it("throws when the file declares a different id", () => {
    const dir = mkdtempSync(join(tmpdir(), "tpl-")) + "/";
    const body = {
      template_id: "other",
      fields: [{ name: "a", kind: "text" }],
      theme_colors: { primary: "#fff" },
    };
    writeFileSync(`${dir}mine.json`, JSON.stringify(body));
    expect(() => loadTemplate("mine", dir)).toThrow(/declares id other/);
  });
});

describe("countWords", () => {
  // Expected values are what Python's len(text.split()) returns on the same string
  // (measured with python3 on 2026-12-26).
  it.each([
    ["", 0],
    ["one", 1],
    ["  leading and trailing  ", 3],
    ["tabs\tand\nnewlines", 3],
    ["non\u00a0breaking", 2],
    ["em\u2003space", 2],
    ["ideographic\u3000space", 2],
    [" \u00a0 ", 0],
    ["zero\u200bwidth", 1],
  ])("matches Python on %j", (s, n) => {
    expect(countWords(s)).toBe(n);
  });

  // Known divergences from Python str.split(): JS \s includes U+FEFF and excludes the
  // C0 separators U+001C-001F and U+0085. Pinned so a change is noticed; not claimed equal.
  it.each([
    ["a\ufeffb", 2, 1],
    ["a\x1cb", 1, 2],
    ["a\x85b", 1, 2],
  ])("diverges from Python on %j (JS %i, Python %i)", (s, js) => {
    expect(countWords(s)).toBe(js);
  });
});

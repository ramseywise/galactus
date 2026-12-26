import { describe, expect, it } from "vitest";
import { loadTemplate } from "../contract.js";
import { isValid, validate } from "../validator.js";

const template = loadTemplate("two_column_brief");
const words = (n: number): string => Array.from({ length: n }, () => "w").join(" ");

function good(): Record<string, string> {
  return {
    headline: words(5),
    subheadline: words(10),
    column_left: words(70),
    column_right: words(70),
    pull_quote: words(10),
    cta: words(5),
    hero_image: "{{hero_image}}",
    sender_logo: "{{sender_logo}}",
    accent_color: "primary",
  };
}

const constraintsFor = (draft: Record<string, string>, field: string): string[] =>
  validate(draft, template)
    .filter((v) => v.field === field)
    .map((v) => v.constraint);

describe("a valid draft", () => {
  it("has no violations", () => {
    expect(validate(good(), template)).toEqual([]);
    expect(isValid(good(), template)).toBe(true);
  });
});

describe("headline 3-9 words", () => {
  it.each([
    [2, ["min_words"]],
    [3, []],
    [9, []],
    [10, ["max_words"]],
  ])("%i words", (n, expected) => {
    expect(constraintsFor({ ...good(), headline: words(n) }, "headline")).toEqual(expected);
  });
});

describe("column 60-95 words", () => {
  it.each([
    [59, ["min_words"]],
    [60, []],
    [95, []],
    [96, ["max_words"]],
  ])("%i words", (n, expected) => {
    expect(constraintsFor({ ...good(), column_left: words(n) }, "column_left")).toEqual(expected);
  });
});

describe("character ceiling is independent of the word ceiling", () => {
  it("a headline within 9 words can still breach 70 chars", () => {
    const long = Array.from({ length: 5 }, () => "x".repeat(20)).join(" ");
    const v = validate({ ...good(), headline: long }, template);
    expect(v.map((x) => x.constraint)).toEqual(["max_chars"]);
    expect(v[0]).toMatchObject({ actual: 104, limit: 70 });
  });

  it("many short words can breach the word ceiling inside the char ceiling", () => {
    expect(constraintsFor({ ...good(), headline: words(10) }, "headline")).toEqual(["max_words"]);
  });

  it("counts code points, not UTF-16 units", () => {
    // 69 astral characters in one word is 69 code points but 138 UTF-16 units.
    const astral = "\u{1F600}".repeat(35);
    expect(constraintsFor({ ...good(), headline: `${astral} b c` }, "headline")).toEqual([]);
  });
});

describe("reports everything at once", () => {
  it("returns every violation, with computed hints", () => {
    const v = validate({ ...good(), headline: words(14), cta: words(20) }, template);
    expect(v.map((x) => [x.field, x.constraint])).toEqual([
      ["headline", "max_words"],
      ["cta", "max_words"],
    ]);
    expect(v[0]?.repairHint).toBe("Shorten 'headline' from 14 to at most 9 words.");
  });
});

describe("required and unknown fields", () => {
  it("flags a missing field", () => {
    const d = good();
    delete d["cta"];
    expect(validate(d, template)).toMatchObject([{ field: "cta", constraint: "required" }]);
  });

  it("flags unknown fields, sorted", () => {
    const v = validate({ ...good(), zeta: "x", alpha: "y" }, template);
    expect(v.map((x) => [x.field, x.constraint])).toEqual([
      ["alpha", "unknown_field"],
      ["zeta", "unknown_field"],
    ]);
  });

  it("does not let a prototype key pass as a field", () => {
    const d = good();
    delete d["accent_color"];
    expect(validate(d, template)).toMatchObject([
      { field: "accent_color", constraint: "required" },
    ]);
  });
});

describe("image_placeholder", () => {
  it.each(["https://x.test/a.png", "/tmp/a.png", "{{Hero}}", "{{}}", "hero", "{{a}} "])(
    "rejects %j",
    (value) => {
      expect(constraintsFor({ ...good(), hero_image: value }, "hero_image")).toEqual([
        "image_placeholder",
      ]);
    },
  );
  it("accepts a snake_case token", () => {
    expect(constraintsFor({ ...good(), hero_image: "{{hero_2}}" }, "hero_image")).toEqual([]);
  });
});

describe("color_ref", () => {
  it("rejects an unknown color name and lists the real ones", () => {
    const v = validate({ ...good(), accent_color: "magenta" }, template);
    expect(v[0]?.constraint).toBe("color_ref");
    expect(v[0]?.limit).toBe("accent, ink, neutral, primary, secondary");
  });

  it("rejects a raw hex literal with a hint that says so", () => {
    const v = validate({ ...good(), accent_color: "#1f3a5f" }, template);
    expect(v[0]?.repairHint).toContain("not a literal value");
  });

  it.each(["toString", "__proto__", "constructor"])("rejects inherited key %s", (name) => {
    expect(constraintsFor({ ...good(), accent_color: name }, "accent_color")).toEqual([
      "color_ref",
    ]);
  });
});

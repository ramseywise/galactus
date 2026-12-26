import { describe, expect, it } from "vitest";
import { countWords } from "../contract.js";
import { applyFallback } from "../fallback.js";
import { isValid, validate } from "../validator.js";
import { req, template, validDraft, words } from "./testkit.js";

describe("applyFallback", () => {
  it("truncates an over-long field at a word boundary and reports it", () => {
    const t = template();
    const draft = { ...validDraft(), headline: words(14, "grow") };
    const r = applyFallback(draft, t);
    expect(r.abstainedFields).toEqual([]);
    expect(r.fallbackFields).toEqual(["headline"]);
    expect(countWords(req(r.draft.headline))).toBe(9);
    expect(isValid(r.draft, t)).toBe(true);
  });

  it("truncates to the char ceiling when words fit but characters do not", () => {
    const t = template();
    const long = Array.from({ length: 9 }, () => "extraordinarily").join(" "); // 9 words, 143 chars
    const r = applyFallback({ ...validDraft(), headline: long }, t);
    expect(req(r.draft.headline).length).toBeLessThanOrEqual(70);
    expect(isValid(r.draft, t)).toBe(true);
    expect(long.startsWith(req(r.draft.headline))).toBe(true);
  });

  it("never pads: a column below the floor abstains and the field is named", () => {
    const t = template();
    const r = applyFallback({ ...validDraft(), column_left: words(12) }, t);
    expect(r.abstainedFields).toEqual(["column_left"]);
    expect(r.fallbackFields).toEqual([]);
  });

  it("abstains when truncation lands below the floor", () => {
    const t = template();
    // 100 words of 7 chars: the 620 char ceiling truncates to 77 words (fine) -> make it land low:
    const huge = Array.from({ length: 5 }, () => "x".repeat(200)).join(" "); // 5 words, > 620 chars
    const r = applyFallback({ ...validDraft(), column_right: huge }, t);
    expect(r.abstainedFields).toEqual(["column_right"]);
  });

  it("reports a text field cut to nothing as abstained, never as an empty ok field", () => {
    const t = template();
    // One unbroken word over the 130 char ceiling: word-boundary truncation leaves nothing.
    const r = applyFallback({ ...validDraft(), subheadline: "x".repeat(200) }, t);
    expect(r.abstainedFields).toEqual(["subheadline"]);
    expect(r.fallbackFields).not.toContain("subheadline");
  });

  it("resets placeholder and colour fields mechanically", () => {
    const t = template();
    const r = applyFallback(
      { ...validDraft(), hero_image: "https://x/y.png", accent_color: "#ff0000" },
      t,
    );
    expect(r.draft.hero_image).toBe("{{hero_image}}");
    expect(r.draft.accent_color).toBe(Object.keys(t.theme_colors)[0]);
    expect(r.fallbackFields.sort()).toEqual(["accent_color", "hero_image"]);
    expect(validate(r.draft, t)).toEqual([]);
  });

  it("drops unknown fields", () => {
    const t = template();
    const r = applyFallback({ ...validDraft(), extra: "x" }, t);
    expect(r.draft).not.toHaveProperty("extra");
    expect(r.fallbackFields).toEqual(["extra"]);
  });

  it("does not invent a missing text field", () => {
    const t = template();
    const { cta: _cta, ...rest } = validDraft();
    const r = applyFallback(rest, t);
    expect(r.abstainedFields).toEqual(["cta"]);
  });

  it("leaves a valid draft untouched", () => {
    const t = template();
    const r = applyFallback(validDraft(), t);
    expect(r.fallbackFields).toEqual([]);
    expect(r.draft).toEqual(validDraft());
  });
});

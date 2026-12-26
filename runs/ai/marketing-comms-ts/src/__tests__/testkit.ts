// Shared test helpers. Not a test file (vitest only collects *.test.ts).
import { loadTemplate, type LayoutTemplate } from "../contract.js";

export const template = (): LayoutTemplate => loadTemplate("two_column_brief");

const words = (n: number, w = "word"): string => Array.from({ length: n }, () => w).join(" ");

/** A draft that satisfies every constraint of the shipped template. */
export const validDraft = (): Record<string, string> => ({
  headline: "A partnership built for growth",
  subheadline: "Two teams, one plan",
  column_left: words(70, "alpha"),
  column_right: words(70, "beta"),
  pull_quote: "Better together",
  cta: "Book a call",
  hero_image: "{{hero_image}}",
  sender_logo: "{{sender_logo}}",
  accent_color: "primary",
});

export const facts = { sender: ["Sender makes widgets."], receiver: ["Receiver sells widgets."] };

export const draftJson = (over: Record<string, string> = {}): string =>
  JSON.stringify({ ...validDraft(), ...over });

export { words };

/** Narrow `T | undefined` in a test without a non-null assertion; failing loudly if absent. */
export function req<T>(value: T | undefined): T {
  if (value === undefined) {
    throw new Error("expected a value, got undefined");
  }
  return value;
}

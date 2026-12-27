// Every environment variable the code reads must be documented in .env.example, so a new
// deployment or machine does not find out about a variable from an incident. The scan finds
// `process.env.NAME`, `process.env['NAME']` and `const { NAME } = process.env` in non-test
// source. It does NOT catch a dynamic read (a name passed to a helper, or built from a
// template string): list those in .env.example by hand and check them when you add one.
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const SRC = join(dirname(fileURLToPath(import.meta.url)), "..");
const SKIP_DIRS = new Set(["node_modules", "dist", "__tests__"]);

// Set by the platform, npm or the CI runner; never in a .env file.
const PLATFORM = new Set(["NODE_ENV", "CI", "INIT_CWD", "HOME", "PATH"]);

// Read by the code and deliberately not in .env.example. Every entry carries its reason.
const NOT_DOCUMENTED: Record<string, string> = {};

function findExample(from: string): string {
  let dir = from;
  for (;;) {
    const candidate = join(dir, ".env.example");
    if (existsSync(candidate)) {
      return candidate;
    }
    const parent = dirname(dir);
    if (parent === dir) {
      throw new Error(`no .env.example above ${from}`);
    }
    dir = parent;
  }
}

function sources(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      if (!SKIP_DIRS.has(name)) {
        out.push(...sources(p));
      }
    } else if (
      /\.(ts|tsx|mjs|mts)$/.test(name) &&
      !/\.test\.tsx?$/.test(name)
    ) {
      out.push(p);
    }
  }
  return out;
}

/** Pure: the names read directly off process.env in a source text. */
export function envReads(src: string): Set<string> {
  const names = new Set<string>();
  for (const m of src.matchAll(/process\.env\.([A-Z][A-Z0-9_]*)/g)) {
    names.add(m[1]!);
  }
  for (const m of src.matchAll(
    /process\.env\[\s*['"]([A-Z][A-Z0-9_]*)['"]\s*\]/g,
  )) {
    names.add(m[1]!);
  }
  for (const m of src.matchAll(/\{([^}]*)\}\s*=\s*process\.env\b/g)) {
    for (const part of m[1]!.split(",")) {
      const name = part.trim().split(/[\s:=]/)[0];
      if (name && /^[A-Z][A-Z0-9_]*$/.test(name)) {
        names.add(name);
      }
    }
  }
  return names;
}

/** Pure: names with a `NAME=` line in an env example, commented out or not. */
export function documented(text: string): Set<string> {
  const names = new Set<string>();
  for (const line of text.split("\n")) {
    const m = /^#?\s*([A-Z][A-Z0-9_]*)=/.exec(line);
    if (m) {
      names.add(m[1]!);
    }
  }
  return names;
}

const EXAMPLE = findExample(SRC);

function allReads(): Map<string, string> {
  const reads = new Map<string, string>();
  for (const file of sources(SRC)) {
    for (const name of envReads(readFileSync(file, "utf8"))) {
      if (!reads.has(name)) {
        reads.set(name, file.slice(SRC.length + 1));
      }
    }
  }
  return reads;
}

describe(".env.example", () => {
  it("envReads finds the three direct forms", () => {
    const src =
      "process.env.A_ONE; process.env['B_TWO']; const { C_THREE, D_FOUR = 1, lower } = process.env";
    expect([...envReads(src)].sort()).toEqual([
      "A_ONE",
      "B_TWO",
      "C_THREE",
      "D_FOUR",
    ]);
  });

  it("documented counts commented entries and ignores prose", () => {
    expect(
      [...documented("A=1\n# B=2\n# a prose line: nothing\n")].sort(),
    ).toEqual(["A", "B"]);
  });

  it("finds reads at all, so an empty walk cannot pass", () => {
    expect(allReads().size).toBeGreaterThan(0);
  });

  it("documents every variable the code reads", () => {
    const doc = documented(readFileSync(EXAMPLE, "utf8"));
    const missing = [...allReads()]
      .filter(
        ([name]) =>
          !doc.has(name) && !PLATFORM.has(name) && !(name in NOT_DOCUMENTED),
      )
      .map(([name, file]) => `${name} (read in ${file})`);
    expect(
      missing,
      `Add each to .env.example with a one-line comment, or to NOT_DOCUMENTED here with a reason:\n${missing.join("\n")}`,
    ).toEqual([]);
  });

  it("break-it: a read with no NAME= line is the thing the check reports", () => {
    const doc = documented("KNOWN=1\n");
    expect(
      [...envReads("process.env.NEW_KNOB")].filter((n) => !doc.has(n)),
    ).toEqual(["NEW_KNOB"]);
  });

  it("has no stale allowlist entries and lists no platform variable as an entry", () => {
    const doc = documented(readFileSync(EXAMPLE, "utf8"));
    const reads = allReads();
    for (const [name, reason] of Object.entries(NOT_DOCUMENTED)) {
      expect(reason.trim(), `${name} needs a reason`).not.toBe("");
      expect(reads.has(name), `${name} is listed but nothing reads it`).toBe(
        true,
      );
      expect(
        doc.has(name),
        `${name} is documented now: remove it from NOT_DOCUMENTED`,
      ).toBe(false);
    }
    expect([...PLATFORM].filter((n) => doc.has(n))).toEqual([]);
  });
});

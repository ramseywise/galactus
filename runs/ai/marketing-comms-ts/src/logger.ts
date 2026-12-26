// A minimal JSON-line logger (design D6): no logging dependency. Redaction is by field name,
// here, not at call sites (app-boundaries.md section 5.5).
export interface Logger {
  log(fields: Record<string, unknown>): void;
}

const SECRET_NAME = /key|secret|token|authorization|password|cookie/i;

function redact(value: unknown, seen: WeakSet<object>): unknown {
  if (typeof value !== "object" || value === null) {
    return value;
  }
  if (seen.has(value)) {
    return "[circular]";
  }
  seen.add(value);
  if (Array.isArray(value)) {
    return value.map((v) => redact(v, seen));
  }
  return Object.fromEntries(
    Object.entries(value).map(([k, v]) => [
      k,
      SECRET_NAME.test(k) ? "[redacted]" : redact(v, seen),
    ]),
  );
}

export function createLogger(
  write: (line: string) => void = (line) => {
    process.stderr.write(line);
  },
): Logger {
  return {
    log(fields) {
      write(JSON.stringify(redact(fields, new WeakSet())) + "\n");
    },
  };
}

export const silentLogger: Logger = { log: () => undefined };

// The HTTP surface: POST /generate and GET /healthz.
//
// Trust lines applied (app-boundaries.md):
//   section 2.2/2.3  route enumeration: see __tests__/routes.test.ts; the auth guard below is
//                    tagged so a test can tell a guarded route from an unguarded one.
//   section 2.6      request schema is strict (unknown keys rejected); every string and array
//                    has a maximum (LIMITS in config.ts).
//   section 2.7      one error shape, no exception text to clients, app-level catch-all.
//   section 2.8      body size counted in bytes as received (capBody), not trusted from a header.
//   section 3.1-3.6  per-caller rate limit, counted after auth, fails CLOSED (503).
//   section 5.5      secrets are scrubbed from logged error text; the logger redacts by name.
//   section 5.6      a guard that cannot decide refuses (503); it never lets a request through.
// Tenant or scope is never read from the body (contract 3): the schema has no such key and is
// strict, so one is rejected with 422.
import { createHash, timingSafeEqual } from "node:crypto";
import { zValidator } from "@hono/zod-validator";
import { getConnInfo } from "@hono/node-server/conninfo";
import { Hono, type Context, type MiddlewareHandler } from "hono";
import { HTTPException } from "hono/http-exception";
import { z } from "zod";
import { LIMITS, type Config } from "./config.js";
import { loadTemplate as defaultLoadTemplate, type LayoutTemplate } from "./contract.js";
import { generate } from "./generate.js";
import { silentLogger, type Logger } from "./logger.js";
import type { ModelClient } from "./model/client.js";
import { createRateLimiter, type RateLimiter } from "./ratelimit.js";

const DEFAULT_TEMPLATE_ID = "two_column_brief";

const requestSchema = z.strictObject({
  brief: z
    .string()
    .max(LIMITS.maxBriefChars)
    .refine((s) => s.trim().length > 0, "brief must not be blank"),
  facts: z.strictObject({
    sender: z.array(z.string().max(LIMITS.maxFactChars)).max(LIMITS.maxFacts),
    receiver: z.array(z.string().max(LIMITS.maxFactChars)).max(LIMITS.maxFacts),
  }),
  templateId: z
    .string()
    .max(LIMITS.maxTemplateIdChars)
    .regex(/^[a-z0-9_]+$/)
    .default(DEFAULT_TEMPLATE_ID),
});

// ---- the one error shape (section 2.7) ----

const MESSAGES: Record<string, string> = {
  unauthorized: "missing or invalid API key",
  payload_too_large: "request body too large",
  invalid_request: "request failed validation",
  unknown_template: "unknown template",
  bad_request: "malformed request",
  rate_limited: "too many requests",
  limiter_unavailable: "service temporarily unavailable",
  upstream_error: "the model call failed",
  not_found: "no such route",
  internal_error: "internal error",
};

type Status = 400 | 401 | 404 | 413 | 422 | 429 | 500 | 502 | 503;

function fail(
  c: Context,
  status: Status,
  code: keyof typeof MESSAGES,
  extra: Record<string, unknown> = {},
): Response {
  return c.json({ error: { code, message: MESSAGES[code], ...extra } }, status);
}

// ---- auth guard, tagged so the enumeration test can see it ----

const AUTH_GUARD = Symbol("authGuard");

export const isAuthGuard = (handler: unknown): boolean =>
  typeof handler === "function" &&
  (handler as unknown as Record<symbol, unknown>)[AUTH_GUARD] === true;

const digest = (s: string): Buffer => createHash("sha256").update(s).digest();

/** Auth value `key`: a shared secret from the `x-api-key` header, compared in constant time. */
export function keyGuard(sharedKey: string): MiddlewareHandler {
  const expected = digest(sharedKey);
  const guard: MiddlewareHandler = async (c, next) => {
    const presented = c.req.header("x-api-key");
    if (presented === undefined || !timingSafeEqual(digest(presented), expected)) {
      return fail(c, 401, "unauthorized");
    }
    await next();
  };
  return Object.assign(guard, { [AUTH_GUARD]: true });
}

// ---- body cap in bytes as received (section 2.8) ----
// hono/body-limit trusts a Content-Length that is present and does not count the bytes, so the
// cap is written here: refuse on a declared length over the cap without reading; otherwise
// count what is actually read and abandon the stream at the first chunk that crosses the cap.
function capBody(maxBytes: number): MiddlewareHandler {
  return async (c, next) => {
    const declared = c.req.header("content-length");
    if (declared !== undefined && /^[0-9]+$/.test(declared) && Number(declared) > maxBytes) {
      return fail(c, 413, "payload_too_large");
    }
    const body = c.req.raw.body;
    if (body === null) {
      return next();
    }
    const reader = body.getReader();
    const chunks: Uint8Array[] = [];
    let size = 0;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) {
        break;
      }
      size += value.byteLength;
      if (size > maxBytes) {
        await reader.cancel();
        return fail(c, 413, "payload_too_large");
      }
      chunks.push(value);
    }
    const bytes = new Uint8Array(size);
    let offset = 0;
    for (const chunk of chunks) {
      bytes.set(chunk, offset);
      offset += chunk.byteLength;
    }
    c.req.raw = new Request(c.req.raw, { body: bytes });
    await next();
  };
}

export interface AppDeps {
  config: Config;
  client: ModelClient;
  logger?: Logger;
  /** Overridable for tests; defaults to a limiter built from config. */
  limiter?: RateLimiter;
  /** Overridable for tests; defaults to the socket's remote address. */
  callerAddress?: (c: Context) => string | undefined;
  loadTemplate?: (id: string) => LayoutTemplate;
  /** Extra secret values (e.g. the model key) to scrub from logged error text. */
  secrets?: string[];
}

function socketAddress(c: Context): string | undefined {
  try {
    return getConnInfo(c).remote.address;
  } catch {
    return undefined; // no socket (in-process test); the caller falls into one shared bucket
  }
}

const isNoSuchFile = (e: unknown): boolean =>
  typeof e === "object" && e !== null && (e as { code?: unknown }).code === "ENOENT";

export function createApp(deps: AppDeps): Hono {
  const { config, client } = deps;
  const logger = deps.logger ?? silentLogger;
  const secrets = [config.sharedKey, ...(deps.secrets ?? [])].filter((s) => s.length > 0);
  const scrub = (e: unknown): string => {
    let msg = e instanceof Error ? `${e.name}: ${e.message}` : "non-error thrown";
    for (const s of secrets) {
      msg = msg.split(s).join("[redacted]");
    }
    return msg;
  };

  // Window: a person generating a brief sends a few a minute; the caller key is a salted hash of
  // the address, so people behind one address share the budget, which is why the default is not
  // lower. Spend limit: fails closed (see ratelimit.ts).
  const limiter =
    deps.limiter ??
    createRateLimiter({
      limit: config.rateLimitPerMinute,
      windowMs: 60_000,
      salt: config.rateLimitSalt,
    });
  const callerAddress = deps.callerAddress ?? socketAddress;
  const loader = deps.loadTemplate ?? defaultLoadTemplate;
  const templates = new Map<string, LayoutTemplate>();
  const getTemplate = (id: string): LayoutTemplate | undefined => {
    const hit = templates.get(id);
    if (hit !== undefined) {
      return hit;
    }
    try {
      const t = loader(id);
      templates.set(id, t);
      return t;
    } catch (e) {
      if (isNoSuchFile(e)) {
        return undefined;
      }
      throw e;
    }
  };

  const rateGuard: MiddlewareHandler = async (c, next) => {
    let decision;
    try {
      decision = limiter.check(callerAddress(c) ?? "unknown");
    } catch (e) {
      logger.log({
        stage: "rate_limit",
        event: "limiter_unavailable",
        fail: "closed",
        error: scrub(e),
      });
      return fail(c, 503, "limiter_unavailable");
    }
    if (!decision.allowed) {
      c.header("Retry-After", String(decision.retryAfterSeconds));
      return fail(c, 429, "rate_limited");
    }
    await next();
  };

  const app = new Hono();

  // Public, reason: liveness probe; returns a constant, calls no model, spends nothing.
  app.get("/healthz", (c) => c.json({ status: "ok" }));

  // Order, cheapest first: auth, body cap, rate limit (counted after auth, section 3.4), parse.
  app.post(
    "/generate",
    keyGuard(config.sharedKey),
    capBody(config.maxBodyBytes),
    rateGuard,
    zValidator("json", requestSchema, (result, c) => {
      if (!result.success) {
        const issues = result.error.issues.map((i) => ({
          path: i.path.join("."),
          message: i.code === "unrecognized_keys" ? "unknown key" : i.message,
        }));
        return fail(c, 422, "invalid_request", { issues });
      }
      return undefined;
    }),
    async (c) => {
      const body = c.req.valid("json");
      const template = getTemplate(body.templateId);
      if (template === undefined) {
        return fail(c, 422, "unknown_template");
      }
      let result;
      try {
        result = await generate({
          client,
          template,
          brief: body.brief,
          facts: body.facts,
          logger,
          timeoutMs: config.modelTimeoutMs,
          maxTokens: config.maxTokens,
        });
      } catch (e) {
        logger.log({ stage: "model_error", error: scrub(e) });
        return fail(c, 502, "upstream_error");
      }
      if (result.status === "abstained") {
        return c.json({
          status: "abstained",
          fields: result.fields,
          violations: result.violations.map((v) => ({
            field: v.field,
            constraint: v.constraint,
            repair_hint: v.repairHint,
          })),
        });
      }
      return c.json({
        status: "ok",
        draft: result.draft,
        first_pass_valid: result.firstPassValid,
        repaired: result.repaired,
        used_fallback: result.usedFallback,
        fallback_fields: result.fallbackFields,
      });
    },
  );

  app.notFound((c) => fail(c, 404, "not_found"));

  // The catch-all for what no route caught (section 2.7): logged with its cause, answered generic.
  app.onError((err, c) => {
    if (err instanceof HTTPException && err.status >= 400 && err.status < 500) {
      return fail(c, 400, "bad_request");
    }
    logger.log({ stage: "unhandled", error: scrub(err) });
    return fail(c, 500, "internal_error");
  });

  return app;
}

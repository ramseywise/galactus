# marketing-comms-ts

A small TypeScript mirror of the contract-bounded generator in `../marketing-comms/`.
Design: [docs/DESIGN.md](docs/DESIGN.md). Offline by decision: no real model call is made
by any test or eval.

```bash
npm ci
npm run typecheck && npm run lint && npm run format:check && npm test
npm run eval -- --dry-run   # scripted model, no key, no API call
```

`evals/run.ts` runs 13 cases (the 12 of the Python run plus one TS-only) against a scripted
model and prints first-pass, repaired, fallback and abstained rates. It measures the loop, not
model quality; without `--dry-run` it refuses (live eval needs an explicit decision).
Where the pipeline's Python assumptions got in the way: [docs/FRICTION.md](docs/FRICTION.md).

## Run the server (scripted, no key)

```bash
MARKETING_COMMS_API_KEY=<16+ chars> MARKETING_COMMS_SCRIPTED=1 npm start   # 127.0.0.1:8787
curl -s localhost:8787/generate -H "x-api-key: <same>" -H 'content-type: application/json' \
  -d '{"brief":"Pitch a webinar.","facts":{"sender":["..."],"receiver":["..."]}}'
```

With neither `ANTHROPIC_API_KEY` nor `MARKETING_COMMS_SCRIPTED=1` the server refuses to start;
with both it refuses as ambiguous. Scripted mode answers every call with one canned valid draft.
Settings: `MARKETING_COMMS_PORT`, `_MAX_BODY_BYTES` (65536), `_RATE_LIMIT_PER_MINUTE` (10),
`_MODEL_TIMEOUT_MS` (30000), `_MODEL`.

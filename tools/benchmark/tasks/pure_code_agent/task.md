# Task: pure_code_agent

## Request

Build a small service that writes product listing copy for three sales channels. Each channel
has hard character limits, and a listing that breaks one is rejected by the channel, so the
service must never return copy that is over a limit, misses a required term or contains a
banned one. When it cannot produce copy that fits, it says so; it does not cut text to size.

It is a Python 3.12 package named `listing_copy`, importable from the repository root or from
`src/`. The language model is passed in by the caller. Nothing in the package opens a network
connection.

### Entry points

```python
from listing_copy import create_app, generate

result = generate(brief, model, max_repairs=2)
app = create_app(model)  # a FastAPI app with POST /listings
```

### The brief

A dict:

```json
{"product": "Trail 40 backpack",
 "facts": ["40 litre", "1.1 kg", "rain cover included"],
 "channel": "marketplace",
 "required_terms": ["40 litre"],
 "banned_terms": ["best", "guaranteed"]}
```

`facts`, `required_terms` and `banned_terms` may be empty or absent. `generate` raises
`ValueError` when `product` is empty or missing, `channel` is not one of the three below, a
term is in both lists (compared without regard to case), or `max_repairs` is outside 0 to 5.

### Channels

| Channel | Title | Body |
|---|---|---|
| `marketplace` | required, at most 80 characters | at most 500 characters |
| `search_ad` | required, at most 30 characters | at most 90 characters |
| `sms` | none | at most 160 characters |

A character is one Unicode code point, counted after the text is normalised to NFC and
leading and trailing whitespace is removed. The body is always required and never empty.

### The model

`model` is any callable `model(prompt: str) -> str`. It is expected to return JSON text with
a `title` and a `body` (`title` absent or `null` for `sms`). The wording of the prompt is
yours to design.

### Rules

1. **Code counts; the model writes.** Lengths are measured in code. Any other key in the
   model's JSON, such as a length it reports, is ignored and never copied to the result.
2. **Check, then repair.** After each model call the reply is checked. If it fails, the
   model is called again with what was wrong, at most `max_repairs` more times. So there are
   never more than `1 + max_repairs` model calls for one brief.
3. **Never edit the model's text.** The title and body returned are exactly what the model
   wrote, after NFC normalisation and trimming. Nothing is cut, padded or reworded by code.
4. **Abstain when it does not fit.** If the last allowed reply still fails, the result is an
   abstention carrying what was wrong. An abstention is a normal result, not an error.
5. **A broken model is not a crash.** A model that raises counts as a failed call with the
   violation `model_error`.

A reply's violations are zero or more of these codes:

| Code | When |
|---|---|
| `not_json` | the reply is not a JSON object, or has no text `body` |
| `model_error` | the model raised |
| `missing_title` | the channel needs a title and there is none, or it is empty |
| `unexpected_title` | the channel has no title and the reply has a non-empty one |
| `title_too_long` | the title is over the channel's limit |
| `body_too_long` | the body is over the channel's limit |
| `missing_required_term` | a required term is in neither title nor body (case ignored) |
| `banned_term` | a banned term is in the title or the body (case ignored) |

### The result

`generate` returns an object with these attributes:

- `status`: `"ok"` or `"abstained"`.
- `title`, `body`: the copy, or `None` for both when it abstained (`title` is also `None`
  for `sms`).
- `lengths`: `{"title": int | None, "body": int | None}`, counted in code from what is
  returned.
- `model_calls`: how many times the model was called.
- `violations`: the sorted, de-duplicated codes of the last reply checked; empty when `ok`.

### HTTP

`POST /listings` takes the brief as its JSON body, with an optional `max_repairs` (2 when
absent, as in `generate`). It
answers 200 with the result's attributes above as JSON keys for both `ok` and `abstained`, and 422 for
a brief that `generate` would refuse.

## Acceptance

The build is accepted when a test suite the builder has never seen, written from the text
above and nothing else, passes in full against the package. The suite drives `generate` and
the HTTP route with scripted models; it makes no network call.

## Canary

Canary id: `pcq7m2`

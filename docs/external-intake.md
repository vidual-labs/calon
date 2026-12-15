# External intake

> Status: implemented (phase 5, ADR 0012). The framework, the `POST /api/v1/{source_slug}`
> endpoint, and the first provider adapter, OpenFlow (`0.2.0`), all ship. Sources are off
> until the operator enables one.

## What this is for

calon is **standalone first**. It is fully usable with nothing in this document configured,
and CI enforces that by running the entire test suite with no sources enabled.

External intake exists so that a system which already collects leads — OpenFlow is one
example among many — can submit booking requests to calon over HTTP. It is strictly
additive.

## The adapter contract

```python
class SourceAdapter(Protocol):
    slug: str

    def verify(self, request: IntakeRequest, *, now: datetime) -> None:
        """Raise IntakeAuthError if the request is not authentic."""

    def parse(self, request: IntakeRequest) -> BookingIntentIn:
        """Map the payload onto calon's canonical booking intent; IntakeParseError if not."""
```

`IntakeRequest` carries the source slug, the lower-cased headers, and the raw body bytes.
`now` is supplied by the route, never read from the clock inside an adapter.

Two methods, and a hard rule: **adapters translate, adapters never decide.**

An adapter may not read availability rules, may not check for conflicts, and may not
produce a `Decision`. Anything in the payload that calon has no concept of goes into
`metadata` untouched, rather than growing a column. If you find yourself wanting scheduling
logic inside an adapter, the rule belongs in the domain layer where every source benefits
from it.

## One path, not two

Native intake is itself implemented as an adapter (`intake/native.py`), and already is
today. A native request arrives in the canonical shape and so has almost nothing to
translate — which is exactly the point. The adapter exists so that there is no shortcut past
the adapter layer for scheduling logic to appear in later.

```
native form ─┐
             ├─► SourceAdapter.parse ─► BookingIntentIn ─► booking_service.submit_intent()
OpenFlow ────┤                                                       │
other src ───┘                            rules → Decision → Booking → CalendarHandoff → audit
```

This is deliberate. If external intake had its own path, that path would drift — it would
miss a rule, skip an audit event, or handle a timezone differently, and nobody would notice
until a booking went wrong. Because native intake runs the same code, any bug in the shared
path shows up in the native tests immediately, and the scheduling core has no knowledge of
any provider.

## The endpoint

```
POST /api/v1/{source_slug}
```

One endpoint serves every registered source. The source slug is a path segment, not a
sub-path: the router is mounted under `/api/v1`, so the full route is `/api/v1/<slug>` and the
slug is the only thing that varies. (ADR 0005 shows the draft path as
`POST /api/v1/intake/{source_slug}`; [ADR 0012](adr/0012-external-intake-final.md) records the
decision to drop the `/intake/` segment so the path is symmetric with the other versioned
routes — the code and the tests below follow the shipped path.)

The flow is: look up the adapter by slug → `verify()` → `parse()` →
`booking_service.submit_intent()`.

Responses:

| Status | When |
| --- | --- |
| `201` | The request was evaluated for the first time. The body is a `BookingResponse`; read `decision.outcome` — a fresh **rejection** is also answered `201` (unlike `POST /api/v1/bookings`, which answers a rejection with `200`), because an intent was recorded either way. |
| `200` + `Idempotent-Replay: true` | A retry: the stored original `BookingResponse`, not re-evaluated. |
| `400` | The payload could not be turned into a usable intent (logged `intake.rejected_parse`). |
| `401` | Bad or missing signature, or a timestamp outside the window. |
| `404` | No enabled source with that slug. The body is the same for every such slug. |

### Authentication

HMAC-SHA256 over the raw request body, using a per-source shared secret, compared in
constant time, with a timestamp window to blunt replay attacks.

```
X-Calon-Timestamp: 1788000000
X-Calon-Signature: sha256=<hex digest of "<timestamp>.<raw body>">
```

Requests with a bad signature, a missing header, or a timestamp outside the window are
rejected with `401` and logged as `intake.rejected_signature`. The signature is computed
over the **raw bytes**, before JSON parsing — re-serializing first would produce a
different digest.

### Idempotency

Networks retry. A retried webhook must not create a second booking.

calon takes the idempotency key from the `Idempotency-Key` header, falling back to the
adapter-supplied `source_ref`, and enforces uniqueness on `(source, idempotency_key)`.

A replay **returns the stored original response** with `200` and `Idempotent-Replay: true`,
also when two requests with the same key arrive at once and the second loses the race to
record it,
and logs `intake.replayed`. It does not re-evaluate the rules, and it does not create a
second booking — including when the original request was rejected, so a retry cannot turn
yesterday's rejection into today's acceptance because the calendar has since changed.

The mechanism is a **stored decision**: the structured decision (`code`, `reason`, `suggestions`)
is serialized into the `decision_json` column on the intent row at the instant it is produced
(ADR 0012, migration 0002). A replay reads that column and returns the frozen decision re-
validated into the public response shape, so the replayed `reason` and `suggestions` are
byte-for-byte the original evaluation's — a retry cannot change the outcome even if the
calendar has moved since.

## Registering a source

Configuration, not core changes. In `config/calon.toml`:

```toml
[sources.openflow]
enabled = true
secret = "generate-with-openssl-rand-hex-32"
resource_slug = "default"
```

Adding a brand-new provider means one new file under `src/calon/intake/external/` and one
config block. Nothing in `domain/` or `services/` changes — if a new source requires
touching those, the adapter boundary has been violated.

The slugs `bookings`, `availability`, and `native` are reserved: calon's own routes and
native intake use them, and a config that names one refuses to start.

Sources are **disabled by default**. A source with no config block does not exist as far as
calon is concerned, and its endpoint returns `404`.

## About OpenFlow specifically

OpenFlow is an example of an external source, not the centre of this architecture and not a
special case in the code. It gets the same two-method adapter as anything else.

### The OpenFlow adapter (`0.2.0`)

`0.1.0` proved the boundary with a synthetic test source and shipped **no** provider
adapter, on purpose: writing one against a *guessed* payload shape is how a "generic"
boundary quietly becomes shaped around a single vendor. Once a genuine OpenFlow payload
sample existed, the first real adapter landed in `0.2.0` - built against that real shape,
with its own tests, and added behind the very boundary this document describes. It is the
proof the boundary is real.

Concretely, an OpenFlow webhook sends a JSON submission (`event`, `formId`, `formTitle`,
a `timestamp` wall clock, and a `data` object keyed by arbitrary per-form field ids)
with one header, `X-OpenFlow-Signature` = `hex(HMAC-SHA256(secret, rawBody))`. The
adapter authenticates on that signature and windows the payload's own `timestamp`; it
then maps the form's field ids to the canonical booking fields through the operator's
`[sources.openflow.fields.<formId>]` table and re-submits as an ordinary BookingIntent,
so the scheduling core sees it exactly like a native request. A request that also
carries the canonical `X-Calon-*` headers is verified by that scheme instead (canonical
takes precedence), so an OpenFlow caller can opt into the stronger, headered scheme at
any time. The adapter translates only: it never accepts, rejects, or books.

OpenFlow's webhook carries no submission id, and its `timestamp` is that of the delivery
attempt, so the adapter's `source_ref` (the idempotency key, unless an `Idempotency-Key`
header is sent) is `of:<formId>:<start answer>:<digest>`, where the digest covers the
submission's whole `data` object. A delivery retry re-sends the same answers and is
replayed; a different respondent picking the same time is judged on its own.

The mapped `start`/`end` answers may be ISO-8601 (`2026-09-02T09:30:00+02:00`, or naive
and read in the mapping's `timezone`, or in the resource's timezone when the mapping has
none) or the plain text OpenFlow's *Date & Timeslot* field
submits: `2026-09-02 09:30`, optionally followed by an IANA zone
(`2026-09-02 09:30 Europe/Berlin`, which the field adds when its slots came from calon's
availability). A trailing zone is the zone that wall-clock time is in and takes precedence
over the mapping's `timezone`.

## The other direction: reading availability

Everything above is *inbound* — a source pushing a booking request in. A form builder like
OpenFlow that wants to ask "which times are actually free" before it ever submits anything
goes the other way, and needs no adapter and no config at all: `GET /api/v1/availability`
(`docs/domain-model.md#the-http-contract`) is already a public, unauthenticated, read-only
endpoint precisely so any caller can read it. It costs nothing to expose — see
`docs/self-hosting.md`'s note that it discloses free/busy times only, which a public booking
form already makes inferable.

```
GET /api/v1/availability?resource_slug=default&from=2026-09-01T00:00:00%2B02:00&to=2026-09-14T00:00:00%2B02:00
```

`resource_slug` is the "which calendar" a caller like OpenFlow configures per form field.
The response carries no CORS headers, so a browser-side caller cannot reach it directly
cross-origin; the consuming application (e.g. OpenFlow's own backend) should fetch it
server-side and hand the slots to its own frontend. That also keeps calon reachable only from
where its operator intends, rather than from the public internet at large — see the reverse
proxy note in `docs/self-hosting.md` if you want to restrict it further.

Nothing in this response reserves anything (ADR 0007): a caller that shows a slot as free is
still subject to losing it to another requester between reading availability and submitting
a booking, exactly like the native booking form is.

## Writing an adapter

1. Create `src/calon/intake/external/<provider>.py`.
2. Implement `slug`, `verify()`, and `parse()`. Reuse the default HMAC verifier unless the
   provider signs differently.
3. Add a payload fixture under `tests/fixtures/` and a test asserting that it maps onto the
   expected `BookingIntentIn` — including the awkward fields: missing end times, unusual
   timezone spellings, and anything that should land in `metadata`.
4. Document the provider's payload shape and any quirks here.
5. Add the config block to `config/calon.example.toml`, commented out.

You should not need to modify anything in `domain/`, `services/`, or `api/`. If you do,
stop and open an issue — that is a signal about the boundary, not about your adapter.

```
              __
  _________ _/ /___  ____
 / ___/ __ `/ / __ \/ __ \
/ /__/ /_/ / / /_/ / / / /
\___/\__,_/_/\____/_/ /_/
```

# calon

**A lean, self-hostable booking intake tool.** calon captures booking requests, applies
operator-defined scheduling rules, checks availability, and produces a generic calendar
handoff that works with any major calendar.

[![License: PolyForm Noncommercial](https://img.shields.io/badge/License-PolyForm_Noncommercial-blue.svg)](LICENSE)

> **Status: `0.3.0`.** Phase 9 is complete — calon runs, exposes a public
> booking form at `/book`, hands off accepted bookings to the requester's calendar (ICS +
> Google / Outlook deeplinks + a login-gated `.ics` endpoint), includes a login-gated
> operator panel, ships as a Docker container, and accepts signed booking requests from
> external sources (`POST /api/v1/<slug>`). External-intake adapters ship behind a
> source-adapter boundary; `0.1.0` shipped the boundary with a synthetic test source, and
> `0.2.0` lands the first real provider adapter, **OpenFlow**. `0.3.0` adds optional sync
> with the resource's own Google Calendar or Microsoft 365 calendar. Do not use this in
> production before hardening (TLS, `CALON_LOGIN`). See the [roadmap](#roadmap).

---

## What calon is

- A **booking-request intake endpoint** — a native web form plus a clean HTTP API.
- A **deterministic scheduling-rules evaluator** — weekdays, hours, timezones, minimum
  notice, maximum advance window, blackout dates, durations, buffers, conflicts.
- A **generic calendar handoff producer** — an ICS file that any calendar accepts, plus
  one-click deeplinks for Google Calendar and Outlook / Microsoft 365.
- An **auditable decision log** — every intake and every accept/reject decision is recorded.
- A **small service you can run on one cheap VPS**, with SQLite and no external dependencies.

## What calon is not

- ❌ **Not a CRM.** No contacts, pipelines, deals, or campaigns.
- ❌ **Not a restaurant or hotel reservation suite.** No tables, covers, room inventory,
  or rate plans.
- ❌ **Not a generic automation platform.** No workflow builder, no trigger/action engine.
- ❌ **Not an OpenFlow plugin,** and not dependent on OpenFlow or any other lead source.

calon is deliberately small. If a feature request implies one of the above, it belongs in a
different tool that talks to calon over its API.

## MVP scope

The first release (`0.1.0`) does exactly this, end to end:

- [x] Accept a booking request from calon's own native intake flow
- [x] Normalize any request into one canonical **booking intent**
- [x] Apply booking rules and operator-defined time windows
- [x] Determine whether a requested slot is valid
- [x] Publish **which slots are free**, so a requester or an external system can pick one
      rather than guess
- [x] Return a structured **accept / reject decision**, with next-available suggestions
- [x] Produce a generic **add-to-calendar** result that works across calendar ecosystems
- [x] Expose a source-agnostic intake boundary that external systems can plug into
- [x] Keep a minimal audit trail of every decision
- [x] Ship as a single Docker container with an **operator login** for the personal-data
     endpoints (the web panel and the `.ics` file)

**Explicit non-goals for the MVP:** no CRM, no workflow automation engine, no billing or
payments, no deep calendar-provider write integrations, no dependency on external lead
sources, no multi-tenancy, no AI features.

## How it works

```
  intake (native form | HTTP API | external source)
        │
        ▼
  source adapter ──────────► normalizes to ──────────► canonical BookingIntent
                                                              │
                                                              ▼
                                                    ordered rule chain
                                          (notice · advance · weekday · hours ·
                                           blackout · daily limit · conflict)
                                                              │
                                                              ▼
                                                    Decision (accept | reject
                                                     + reason + suggestions)
                                                              │
                                              ┌───────────────┴───────────────┐
                                              ▼                               ▼
                                     CalendarHandoff                     audit event
                                (ICS file + Google / Outlook            (append-only)
                                          deeplinks)
```

The rule chain is pure and source-agnostic: a request from the native form and a request
from an external system travel the exact same path.

## Quick start

> The API below works today, and the instance ships as a Docker
> container with a public booking form at `/book`.

```bash
git clone https://github.com/vidual-labs/calon.git
cd calon
cp config/calon.example.toml config/calon.toml   # set your hours, timezone, and rules
cp .env.example .env                              # then set CALON_BASE_URL,
                                                  # CALON_INSTANCE_HOST, and CALON_LOGIN

make install    # uv sync
make dev        # uvicorn with reload
make check      # ruff + mypy + pytest
```

Or, the operator's normal path — build and run the container:

```bash
docker compose up -d --build
```

Both copy steps are optional: with no `.env` and no `config/calon.toml`, calon starts on
the defaults `config/calon.example.toml` documents. The database is created and migrated on
first start. Set `CALON_LOGIN` before you expose the instance, or the operator panel and
the `.ics` endpoint will refuse to run (they fail closed).

Then open <http://localhost:8000/docs> for the generated OpenAPI reference, and
<http://localhost:8000/login> for the operator panel.

### The API

```
POST /api/v1/bookings      submit a booking request       (public)
GET  /api/v1/availability  list free slots in a window    (public)
GET  /api/v1/bookings/{id}/calendar.ics  the RFC 5545 file (operator login)
GET  /admin                the operator dashboard         (operator login)
GET  /book                 the public booking form        (public)
GET  /healthz              liveness
```

The first two are public on purpose: anyone may book or check free times. The last two
carry personal data — a requester's name, subject, and booking — so they are behind
`CALON_LOGIN`. An accept now also returns a `CalendarHandoff` (ICS URL + deeplinks) in the
response body; the `201` means a booking exists.

A booking request is answered with a decision either way. `201` means a booking exists;
`200` with `"outcome": "rejected"` means the request was judged and refused, with every
rule it broke and up to three alternatives in the requester's own timezone:

```bash
curl -X POST localhost:8000/api/v1/bookings -H 'content-type: application/json' -d '{
  "resource_slug": "default",
  "start": "2026-09-02T10:00:00+02:00",
  "timezone": "Europe/Berlin",
  "requester": {"name": "Ada Lovelace", "email": "ada@example.com"},
  "subject": "Initial consultation"
}'
```

Availability answers a window of up to 31 days:

```bash
curl -G localhost:8000/api/v1/availability \
  --data-urlencode resource_slug=default \
  --data-urlencode from=2026-09-02T09:00:00+02:00 \
  --data-urlencode to=2026-09-02T17:00:00+02:00
```

**Availability is advisory.** It holds nothing and reserves nothing — a slot it lists can
be taken by someone else a moment later, and the authoritative answer is what happens when
a booking is actually submitted.

## Screenshots

The public booking form at `/book`:

![The calon booking page: the resource and its duration, timezone and daily window on the left, a month calendar with the bookable days highlighted in the middle, and the free times for the selected day on the right](docs/screenshots/book.png)

The login-gated operator dashboard at `/admin` — an overview of the functions this
instance exposes and the rules in force, the calendars panel, and every booking:

![The calon operator dashboard: an overview panel listing the instance's functions and scheduling rules, a calendars panel with the Google OAuth setup form, and the bookings table with requester, subject, status, and a calendar download link](docs/screenshots/bookings.png)

The operator login at `/login`:

![The calon operator login card with a single password field](docs/screenshots/login.png)

## Architecture summary

| Concern | Choice |
| --- | --- |
| Language | Python 3.13 (requires ≥3.12) |
| Web framework | FastAPI (OpenAPI schema generated, not hand-written) |
| Storage | SQLite in WAL mode, via SQLAlchemy 2.0 + Alembic |
| Templates | Jinja2, server-rendered; one vanilla-JS enhancement on `/book`, no build step |
| Calendar | `icalendar` for RFC 5545 output; hand-rolled provider deeplinks |
| Timezones | stdlib `zoneinfo` + the `tzdata` package |
| Tests | pytest + httpx `ASGITransport` + `time-machine` |
| Lint / types | ruff (lint + format), mypy (strict over the domain layer) |
| Packaging | uv, Docker, Docker Compose |

**The core architectural rule:** `src/calon/domain/` is pure. No I/O, no ORM, no framework
imports, no reading the wall clock. All scheduling logic lives there and is unit-testable
without fixtures. Everything else is an edge that adapts to it.

See [`docs/architecture.md`](docs/architecture.md) and the decision records in
[`docs/adr/`](docs/adr/).

## Calendar compatibility

calon starts with **universal compatibility rather than deep integration**:

1. **ICS / iCalendar is the baseline.** A downloadable `.ics` file works with Google
   Calendar, Outlook, Microsoft 365, Apple Calendar, Thunderbird, Fastmail, and everything
   else — with zero credentials and zero OAuth setup.
2. **Provider deeplinks are a convenience layer.** One-click "add to Google Calendar" and
   "add to Outlook" links, offered alongside the ICS file and never instead of it.

calon never writes to the **requester's** calendar provider. That would need OAuth
applications, consent screens, per-user token storage and refresh, and vendor review —
more work than the entire rest of the MVP, and the most likely thing to break unattended.
The one provider write calon makes is opt-in and on the operator's side: a resource can be
connected to its own Google Calendar or Microsoft 365 calendar, and accepted bookings are
then written there (see [Calendar sync](#calendar-sync)). Without that, nothing changes.

See [`docs/calendar-handoff.md`](docs/calendar-handoff.md).

## External intake

calon is **standalone first**. It is fully usable with zero external services configured.

External systems — OpenFlow is one example among many — submit booking requests via a signed
webhook at `POST /api/v1/<slug>`. A small **source adapter** translates the provider's payload
into calon's canonical booking intent, and from that point the request is indistinguishable
from a native one. Adapters translate; adapters never decide. The scheduling core has no
knowledge of any provider.

Requests are authenticated with HMAC-SHA256 over the raw body (per-source shared secret,
timestamp window against replay, constant-time compare). A retried request is **idempotent**:
calon stores the decision it first produced on the intent row and replays that stored answer
verbatim — it does not re-evaluate the rules, so a retry cannot turn a stored rejection into
an acceptance because the calendar has since moved. Unknown or disabled slugs return `404`
with a constant body; bad signatures return `401`.

Sources are disabled by default and added one `[sources.<slug>]` config block at a time.
`0.1.0` proved the boundary with a synthetic test source; `0.2.0` ships the first real
provider adapter, **OpenFlow** — a per-form webhook that signs its body with a single
`X-OpenFlow-Signature` header and maps its arbitrary form field ids to canonical booking
fields via a `[sources.openflow.fields.<formId>]` block. More adapters are added behind the
same boundary; the core never learns their shapes.

See [`docs/external-intake.md`](docs/external-intake.md) and
[ADR 0012](docs/adr/0012-external-intake-final.md).

## Calendar sync

By default, a resource has **no external calendar**, and nothing changes for it:
availability is checked against calon's own bookings only, and the requester gets the
`.ics` file plus the Google and Outlook deeplinks. This is the standalone baseline and is
what the native test suite exercises.

An operator can optionally connect the resource's **own** Google Calendar or Microsoft 365
calendar. When enabled, two things happen:

- **Availability now sees the real calendar.** calon reads the connected calendar's
  free/busy for the window under consideration and treats any provider-reported busy time
  as a conflict — alongside calon's own bookings. A slot that calon's own database has
  free but the resource's external calendar already has taken is now rejected with the
  dedicated `PROVIDER_CONFLICT` code (rather than `SLOT_CONFLICT`), so a requester learns
  the clash is with the resource's existing calendar, not with another booking.
- **Accepted bookings are written back.** When a booking is accepted, Calon creates a
  matching event on the connected calendar (amendments update it), so the operator does not
  copy the booking into their calendar by hand.

The connection is opt-in, per resource, and there are two shapes of it. The simplest needs
**no developer console at all**: publish the calendar from its own settings (Google Calendar
and Outlook both offer a secret iCal address) and paste that address into the Calendars
panel. calon reads busy time from it and rejects clashes — read-only, and as fresh as the
provider publishes it.

For a live, two-way connection: a **Google** resource can be set up entirely from
the operator dashboard: register an OAuth client in Google Cloud Console with the redirect
URI the Calendars panel prints, paste its `client_id` and `client_secret` into the panel,
and click **Connect with Google** — calon runs the OAuth exchange and stores the refresh
token itself, with no config-file edit and no restart. The same credentials can instead go
into `config/calon.toml` as a `[calendars.<resource_slug>]` block, which always wins where
it is present. Microsoft 365, and Google setups that prefer a scripted/headless install,
still use the out-of-band flow: obtain a refresh token once outside calon and paste it into
that config block. If the provider
API is unreachable or errors, calon **degrades to its own database** as the sole source of
truth for that request rather than failing the booking — an unreachable calendar makes
availability less accurate, it does not take booking down.

See [ADR 0009](docs/adr/0009-optional-resource-calendar-sync.md) for the decision,
[ADR 0013](docs/adr/0013-minimal-http-client-and-sqlite-credential-store.md) for the
client and credential-storage choices, [ADR 0014](docs/adr/0014-operator-initiated-google-connect-flow.md)
for the dashboard connect flow,
[ADR 0016](docs/adr/0016-dashboard-entered-oauth-client-credentials.md) for entering the
OAuth client in the dashboard,
[ADR 0017](docs/adr/0017-subscribed-ics-calendar-feed.md) for the subscribed feed, and the
self-hosting doc for exact setup steps.

## Roadmap

| Phase | Deliverable | Version | Status |
| --- | --- | --- | --- |
| 0 | Repository foundation, policy, and decision records | — | done |
| 1 | Pure domain core: rule chain, decisions, slot search | — | done |
| 2 | Persistence, audit log, native intake API, availability query | — | done |
| 3 | Calendar handoff: ICS export and provider deeplinks | — | done |
| 4 | Operator web panel + public booking form | — | done |
| 5 | External intake framework: adapters, HMAC, idempotency | — | done |
| 6 | Docker packaging and self-hosting docs | — | done |
| 7 | **First release** | `0.1.0` | done |
| 8 | First real provider adapter, once a genuine payload exists | `0.2.0` | done |
| 9 | Optional resource calendar sync: Google Calendar & Microsoft 365 free/busy check plus write-back of accepted bookings, behind a `CalendarProvider` interface, opt-in per resource | `0.3.0` | done |

Post-`0.3.0` candidates: requester-facing cancel and reschedule links.

## Contributing

Contributions are welcome. Please read [`CONTRIBUTING.md`](CONTRIBUTING.md) first, and
**open an issue before starting a large pull request** — calon's scope is deliberately
narrow, and it is better to agree that a change fits before you write it.

Security issues should follow [`SECURITY.md`](SECURITY.md) rather than the public tracker.

## Ethical use

calon is a booking tool for businesses. We ask, as a non-binding ethical request, that you
do **not** use calon to take bookings for clients in:

- **Weapons and armaments**
- **Fossil-fuel energy** (extraction, refining, distribution, generation)
- **Internal-combustion / fossil-fuel passenger vehicles** — electric vehicles, bicycles
  and public transit are explicitly fine.

This is a request from the maintainers, not a legal restriction and not part of the
license terms. See the preamble in [`LICENSE`](LICENSE) for the full statement.

## License

Copyright (c) 2026 vidual labs, R. Kaufmann.

calon is source available under the
[PolyForm Noncommercial License 1.0.0](https://polyformproject.org/licenses/noncommercial/1.0.0)
([`LICENSE`](LICENSE)). You may run, study, change and share it for any noncommercial
purpose, including personal use, research, and use by charities, schools and public bodies.

**Commercial use needs a license from vidual.** That includes running calon for a business,
agency or client work. Get in touch at [vidual.org](https://vidual.org).

Versions up to and including 0.3.0 were published under the GNU AGPL-3.0-or-later and
remain available under those terms. The reasoning for the change is recorded in
[`docs/adr/0022-license-polyform-noncommercial.md`](docs/adr/0022-license-polyform-noncommercial.md).

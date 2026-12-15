<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img alt="calon" src="docs/assets/logo-light.svg" width="200" height="56">
  </picture>
</p>

<p align="center">
  <b>A lean, self-hostable booking intake tool.</b><br>
  Capture requests, apply your scheduling rules, check availability,<br>
  and hand off to any major calendar.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: PolyForm Noncommercial 1.0.0" src="https://img.shields.io/badge/license-PolyForm_Noncommercial-blue.svg"></a>
  <a href="CHANGELOG.md"><img alt="Version 0.3.0" src="https://img.shields.io/badge/version-0.3.0-blue.svg"></a>
  <img alt="Python 3.12 or newer" src="https://img.shields.io/badge/python-%E2%89%A53.12-blue.svg">
</p>

> **Status: `0.3.0`, pre-1.0.** The full booking flow works end to end; harden the instance
> (TLS, `CALON_LOGIN`) before production use. See the [roadmap](docs/roadmap.md).

## What calon is

- A **booking-request intake endpoint** — a native web form plus a clean HTTP API.
- A **deterministic scheduling-rules evaluator** — weekdays, hours, timezones, minimum
  notice, maximum advance window, blackout dates, durations, buffers, conflicts.
- A **generic calendar handoff producer** — an ICS file that any calendar accepts, plus
  one-click deeplinks for Google Calendar and Outlook / Microsoft 365.
- An **auditable decision log** — every intake and every accept/reject decision is recorded.
- A **small service you can run on one cheap VPS**, with SQLite and no external dependencies.

## What calon is not

- **Not a CRM.** No contacts, pipelines, deals, or campaigns.
- **Not a restaurant or hotel reservation suite.** No tables, covers, room inventory,
  or rate plans.
- **Not a generic automation platform.** No workflow builder, no trigger/action engine.
- **Not an OpenFlow plugin,** and not dependent on OpenFlow or any other lead source.
- **Not a calendar sync engine.** The optional calendar connection checks free/busy for the
  booked resource and writes calon's own bookings; it does not mirror arbitrary events.

The tool is deliberately small. Payments, multi-tenancy, and AI features are out of scope
too. If a feature request implies one of the above, it belongs in a different tool that
talks to calon over its API.

## How it works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/flow-dark.svg">
    <img alt="A request flows through six steps: intake (native form, HTTP API, or external source), canonical intent, the ordered rule chain, the accept or reject decision, the calendar handoff (ICS file plus deeplinks), and the append-only audit log." src="docs/assets/flow-light.svg" width="100%">
  </picture>
</p>

Every request, whether from the native form, the HTTP API, or an external source, is
translated by a source adapter into one canonical booking intent. An ordered rule chain
(notice · advance · weekday · hours · blackout · daily limit · conflict) judges it, and the
decision is accept or reject, with the reason and suggested alternatives. An accept comes
with a calendar handoff, and every step lands in an append-only audit log.

The rule chain is pure and source-agnostic: a request from the native form and a request
from an external system travel the exact same path. The full lifecycle is in
[`docs/architecture.md`](docs/architecture.md#request-lifecycle).

## Quick start

```bash
git clone https://github.com/vidual-labs/calon.git
cd calon
cp config/calon.example.toml config/calon.toml    # set your hours, timezone, and rules
cp .env.example .env                              # then set CALON_BASE_URL,
                                                  # CALON_INSTANCE_HOST, and CALON_LOGIN

docker compose up -d --build                      # the operator's normal path
```

To develop without Docker:

```bash
make install    # uv sync
make dev        # uvicorn with reload
make check      # ruff + mypy + pytest
```

Both copy steps are optional: with no `.env` and no `config/calon.toml`, calon starts on
the defaults `config/calon.example.toml` documents. The database is created and migrated on
first start. Set `CALON_LOGIN` before you expose the instance, or the operator panel and
the `.ics` endpoint will refuse to run (they fail closed).

Then open <http://localhost:8000/book> for the booking form,
<http://localhost:8000/docs> for the generated OpenAPI reference, and
<http://localhost:8000/login> for the operator panel. Deployment, TLS, backups, and every
setting are covered in [`docs/self-hosting.md`](docs/self-hosting.md).

### The API

```
POST /api/v1/bookings      submit a booking request       (public)
GET  /api/v1/availability  list free slots in a window    (public)
GET  /api/v1/bookings/{id}/calendar.ics  the RFC 5545 file (operator login)
GET  /admin                the operator dashboard         (operator login)
GET  /book                 the public booking form        (public)
GET  /healthz              liveness
```

The booking and availability endpoints are public on purpose: anyone may book or check
free times. The `.ics` file and the dashboard carry personal data — a requester's name,
subject, and booking — so they are behind `CALON_LOGIN`.

A booking request is answered with a decision either way: `201` means a booking exists and
carries a `CalendarHandoff` (ICS URL + deeplinks); `200` with `"outcome": "rejected"` lists
every rule the request broke and up to three alternatives. **Availability is advisory.** It
holds nothing and reserves nothing — a slot it lists can be taken by someone else a moment
later, and the authoritative answer is what happens when a booking is actually submitted.
Request examples are in [`docs/domain-model.md`](docs/domain-model.md#examples).

## Screenshots

<table>
  <tr>
    <td colspan="2">
      <a href="docs/screenshots/book.png"><img src="docs/screenshots/book.png" width="780" alt="The calon booking page: the resource and its duration, timezone and daily window on the left, a month calendar with the bookable days highlighted in the middle, and the free times for the selected day on the right"></a>
      <br><sub><b>Booking form</b> at <code>/book</code>: the bookable days, then the free times for the day you pick.</sub>
    </td>
  </tr>
  <tr>
    <td valign="top">
      <a href="docs/screenshots/bookings.png"><img src="docs/screenshots/bookings.png" width="460" alt="The calon operator dashboard: an overview panel listing the instance's functions and scheduling rules, a calendars panel with the Google OAuth setup form, and the bookings table with requester, subject, status, and a calendar download link"></a>
      <br><sub><b>Operator dashboard</b> at <code>/admin</code>: the functions and rules in force, the calendars panel, and every booking.</sub>
    </td>
    <td valign="top">
      <a href="docs/screenshots/login.png"><img src="docs/screenshots/login.png" width="290" alt="The calon operator login card with a single password field"></a>
      <br><sub><b>Operator login</b> at <code>/login</code>.</sub>
    </td>
  </tr>
</table>

## Architecture summary

Python, FastAPI, and SQLite in WAL mode (via SQLAlchemy 2.0 and Alembic), with
server-rendered Jinja2 templates and no front-end build step. Packaged with uv and Docker.

**The core architectural rule:** `src/calon/domain/` is pure. No I/O, no ORM, no framework
imports, no reading the wall clock. All scheduling logic lives there and is unit-testable
without fixtures. Everything else is an edge that adapts to it.

The full stack and the reasoning behind each choice are in
[`docs/architecture.md`](docs/architecture.md); the decision records are in
[`docs/adr/`](docs/adr/).

## Calendar compatibility

The handoff aims for **universal compatibility rather than deep integration**:

1. **ICS / iCalendar is the baseline.** A downloadable `.ics` file works with Google
   Calendar, Outlook, Microsoft 365, Apple Calendar, Thunderbird, Fastmail, and everything
   else — with zero credentials and zero OAuth setup.
2. **Provider deeplinks are a convenience layer.** One-click "add to Google Calendar" and
   "add to Outlook" links, offered alongside the ICS file and never instead of it.

Nothing is ever written to the **requester's** calendar provider. That would need OAuth
applications, consent screens, per-user token storage and refresh, and vendor review —
more work than the entire rest of the MVP, and the most likely thing to break unattended.
The one provider write calon makes is opt-in and on the operator's side (see
[Calendar sync](#calendar-sync)). See [`docs/calendar-handoff.md`](docs/calendar-handoff.md).

## External intake

**Standalone first:** calon is fully usable with zero external services configured.

External systems — OpenFlow is one example among many — submit booking requests via a
signed webhook at `POST /api/v1/<slug>`. A small **source adapter** translates the
provider's payload into the canonical booking intent; from that point the request is
indistinguishable from a native one. Adapters translate; adapters never decide.

Requests are authenticated with HMAC-SHA256 over the raw body, and retries are idempotent:
a retry replays the stored original decision instead of re-evaluating the rules. Sources
are disabled by default and enabled one `[sources.<slug>]` config block at a time;
OpenFlow is the first real provider adapter (`0.2.0`).

The endpoint, authentication, idempotency, and the OpenFlow field mapping are in
[`docs/external-intake.md`](docs/external-intake.md) and
[ADR 0012](docs/adr/0012-external-intake-final.md).

## Calendar sync

By default, a resource has **no external calendar**, and nothing changes for it:
availability is checked against calon's own bookings only, and the requester gets the
`.ics` file plus the Google and Outlook deeplinks. This is the standalone baseline.

An operator can optionally connect the resource's **own** Google Calendar or Microsoft 365
calendar. Then:

- **Availability sees the real calendar.** Busy time on the connected calendar counts as a
  conflict alongside calon's own bookings, and a clash with it is rejected with the
  dedicated `PROVIDER_CONFLICT` code (rather than `SLOT_CONFLICT`), so the requester learns
  the clash is with the resource's existing calendar, not with another booking.
- **Accepted bookings are written back.** Each accepted booking becomes an event on the
  connected calendar (amendments update it), so the operator does not copy it by hand.

There are two ways to connect. A **subscribed feed** needs no developer console: paste the
calendar's secret iCal address into the Calendars panel, and calon reads busy time from it
(read-only, as fresh as the provider publishes it). An **OAuth connection** is live and
two-way; Google can be connected entirely from the dashboard, Microsoft 365 through the
config file. If the provider is unreachable, calon **degrades to its own database** for
that request rather than failing the booking.

Setup steps are in [`docs/self-hosting.md`](docs/self-hosting.md#resource-calendar-sync).
Decisions: [ADR 0009](docs/adr/0009-optional-resource-calendar-sync.md) (the sync itself),
[0013](docs/adr/0013-minimal-http-client-and-sqlite-credential-store.md) (client and
credential storage), [0014](docs/adr/0014-operator-initiated-google-connect-flow.md)
(dashboard connect flow),
[0016](docs/adr/0016-dashboard-entered-oauth-client-credentials.md) (OAuth client in the
dashboard), and [0017](docs/adr/0017-subscribed-ics-calendar-feed.md) (subscribed feed).

## Roadmap

Phases 0–9 are done: `0.1.0` was the first release, `0.2.0` added the OpenFlow adapter,
and `0.3.0` added optional calendar sync. Next candidates are requester-facing cancel and
reschedule links. The phase table and the first-release scope are in
[`docs/roadmap.md`](docs/roadmap.md).

## Documentation

| Document | What it covers |
| --- | --- |
| [Self-hosting](docs/self-hosting.md) | Install, configuration, several instances, security, calendar sync setup, backups, upgrades |
| [Architecture](docs/architecture.md) | System shape, request lifecycle, stack choices, concurrency |
| [Domain model](docs/domain-model.md) | Schemas, decision codes, the HTTP contract with examples, tables |
| [Calendar handoff](docs/calendar-handoff.md) | ICS output and provider deeplinks |
| [External intake](docs/external-intake.md) | The source-adapter contract, signed webhooks, OpenFlow |
| [Roadmap](docs/roadmap.md) | Phases, release history, the first-release scope |
| [Decision records](docs/adr/) | Why things are the way they are, one decision per file |
| [Changelog](CHANGELOG.md) | What changed in each release, written for operators |

## Contributing

Contributions are welcome. Please read [`CONTRIBUTING.md`](CONTRIBUTING.md) first, and
**open an issue before starting a large pull request** — the scope is deliberately narrow,
and it is better to agree that a change fits before you write it.

Security issues should follow [`SECURITY.md`](SECURITY.md) rather than the public tracker.

## Ethical use

This is a booking tool for businesses. We ask, as a non-binding ethical request, that you
do **not** use calon to take bookings for clients in:

- **Weapons and armaments**
- **Fossil-fuel energy** (extraction, refining, distribution, generation)
- **Internal-combustion / fossil-fuel passenger vehicles** — electric vehicles, bicycles
  and public transit are explicitly fine.

This is a request from the maintainers, not a legal restriction and not part of the
license terms. See the preamble in [`LICENSE`](LICENSE) for the full statement.

## License

Copyright (c) 2026 vidual labs, R. Kaufmann.

Source available under the
[PolyForm Noncommercial License 1.0.0](https://polyformproject.org/licenses/noncommercial/1.0.0)
([`LICENSE`](LICENSE)). You may run, study, change and share calon for any noncommercial
purpose, including personal use, research, and use by charities, schools and public bodies.

**Commercial use needs a license from vidual.** That includes running calon for a business,
agency or client work. Get in touch at [vidual.org](https://vidual.org).

Versions up to and including 0.3.0 were published under the GNU AGPL-3.0-or-later and
remain available under those terms. The reasoning for the change is recorded in
[`docs/adr/0022-license-polyform-noncommercial.md`](docs/adr/0022-license-polyform-noncommercial.md).

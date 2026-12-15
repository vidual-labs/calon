# Roadmap

How calon was built, phase by phase, and what is being considered next. What has shipped in
each release, in operator terms, is in [`CHANGELOG.md`](../CHANGELOG.md).

## Phases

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

In short: `0.1.0` shipped the source-adapter boundary with a synthetic test source, `0.2.0`
landed the first real provider adapter, **OpenFlow**, and `0.3.0` added optional sync with
the resource's own Google Calendar or Microsoft 365 calendar.

## Next

Post-`0.3.0` candidates: requester-facing cancel and reschedule links.

Operator cancellation from the dashboard is in `[Unreleased]`
([ADR 0020](adr/0020-operator-cancellation.md)); a requester cancel link is proposed in
[ADR 0021](adr/0021-requester-cancel-link.md).

## The first release (`0.1.0`)

The first release does exactly this, end to end:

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

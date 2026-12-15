"""Batch 3 wiring: the whole calendar-sync path, end to end.

These tests exercise the real application over a real SQLite file with a
:class:`calon.calendars.FakeCalendar` swapped into the running app's provider registry —
no HTTP mocks, no network. ``FakeCalendar`` is a deterministic in-memory
:class:`CalendarProvider` (seeded busy spans, recorded upserts, an optional forced
failure), so each test can drive exactly one provider behaviour at a time.

Reaching the registry per request: the ``get_calendar_registry`` dependency reads
``request.app.state.calendar_registry`` at request time, so replacing that attribute on
the live ``TestClient`` app before a request is enough to make the route, the availability
and booking services, and the post-commit write-back all use the fake.

The three areas covered:

* **availability with a provider** — a provider busy span hides the matching slots; a
  failing provider degrades to calon-only availability without an error.
* **bookings with a provider** — an accepted booking is written back to the provider and
  audited ``booking.calendar_synced``; ``calendar_synced`` in the decision is ``True``;
  a failing write-back degrades (the booking stays accepted, ``calendar_synced`` is
  ``False``, and the failure is audited ``booking.calendar_sync_failed``); a resource with
  *no* provider is a silent no-op (no write-back, no audit, ``calendar_synced`` absent /
  ``False``).
* **standalone regression** — the default app (no calendars configured) books and lists
  availability exactly as before; nothing in the wiring changes a provider-less instance's
  behaviour.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy import select

from calon.calendars import CalendarProviderRegistry, FakeCalendar
from calon.db import Database
from calon.models import AuditEvent, Booking
from calon.web import _load_intents
from tests.conftest import booking_payload

__all__: list[str] = []

# A window fully inside the default booking window. NOW is Tuesday 1 Sep 2026 06:00 UTC;
# 10:00 local (08:00 UTC) is a working-day slot on the 15-minute grid.
TOMORROW_10_00 = "2026-09-02T10:00:00+02:00"
TOMORROW_10_30 = "2026-09-02T10:30:00+02:00"
WEDNESDAY_10_00 = "2026-09-02T10:00:00+02:00"
WEDNESDAY_10_30 = "2026-09-02T10:30:00+02:00"
WEDNESDAY_11_00 = "2026-09-02T11:00:00+02:00"


def _install_provider(
    client: TestClient, provider: FakeCalendar, *, resource_slug: str = "default"
) -> None:
    """Swap the live app's provider registry for one holding ``provider``.

    The dependency reads ``app.state.calendar_registry`` at request time, so replacing the
    whole registry (rather than mutating the boot-built one) keeps the change scoped and
    the boot-built registry untouched for other assertions.
    """
    registry = CalendarProviderRegistry({resource_slug: provider})
    client.app.state.calendar_registry = registry  # type: ignore[attr-defined]


def _audit_types(client: TestClient, database: Database) -> list[str]:
    with database.read() as session:
        return [
            event.event_type
            for event in session.scalars(select(AuditEvent).order_by(AuditEvent.seq)).all()
        ]


# --------------------------------------------------------------------------------------
# Availability with a provider
# --------------------------------------------------------------------------------------


def test_availability_hides_slots_the_provider_reports_busy(
    client: TestClient,
) -> None:
    provider = FakeCalendar()
    # A busy span exactly over 10:00-10:30 local (08:00-08:30 UTC).
    provider.seed_busy(
        "default",
        datetime(2026, 9, 2, 8, 0, tzinfo=UTC),
        datetime(2026, 9, 2, 8, 30, tzinfo=UTC),
    )
    _install_provider(client, provider)

    slots = client.get(
        "/api/v1/availability",
        params={"resource_slug": "default", "from": WEDNESDAY_10_00, "to": WEDNESDAY_11_00},
    ).json()["slots"]
    starts = [slot["start"] for slot in slots]

    # 10:00 local overlaps the busy span 08:00-08:30 UTC, so that slot is hidden.
    assert WEDNESDAY_10_00 not in starts
    # The window still returns other, bookable slots.
    assert starts


def test_availability_degrades_to_calon_only_when_the_provider_fails(
    client: TestClient,
) -> None:
    provider = FakeCalendar()
    provider.fail_free_busy = True
    _install_provider(client, provider)

    # A failing provider must not break the read; availability still succeeds.
    response = client.get(
        "/api/v1/availability",
        params={"resource_slug": "default", "from": WEDNESDAY_10_00, "to": WEDNESDAY_11_00},
    )

    assert response.status_code == 200
    # Degrade to calon-only: slots are still offered (no provider data to hide them).
    assert response.json()["slots"]


# --------------------------------------------------------------------------------------
# Bookings with a provider
# --------------------------------------------------------------------------------------


def test_an_accepted_booking_is_written_back_and_audited(
    client: TestClient, database: Database
) -> None:
    provider = FakeCalendar()
    _install_provider(client, provider)

    response = client.post("/api/v1/bookings", json=booking_payload(TOMORROW_10_00, TOMORROW_10_30))

    assert response.status_code == 201
    body = response.json()
    # The response reports the sync succeeded.
    assert body["decision"]["calendar_synced"] is True

    with database.read() as session:
        booking = session.scalars(select(Booking)).one()

    # The event landed in the provider, keyed by the booking's iCal UID.
    assert booking.ics_uid is not None
    synced = provider.event("default", booking.ics_uid)
    assert synced is not None
    assert synced.uid == booking.ics_uid
    assert synced.starts_at_utc == booking.start_utc

    # Regression: the stored ``ics_uid`` used to be minted from the intent's id,
    # while the handoff (and the .ics file) was built from the booking's id — the
    # requester's calendar entry and the provider's event could carry different
    # UIDs for the same booking. All three must now agree on one identity.
    assert body["booking"]["calendar"]["uid"] == booking.ics_uid
    assert booking.ics_uid == f"{booking.id}@localhost"

    # The write-back is audited, and only after the booking was committed.
    types = _audit_types(client, database)
    assert "booking.created" in types
    assert "booking.calendar_synced" in types
    assert types.index("booking.calendar_synced") > types.index("booking.created")


def test_a_failing_write_back_degrades_without_rolling_back_the_booking(
    client: TestClient, database: Database
) -> None:
    provider = FakeCalendar()
    provider.fail_upsert = True
    _install_provider(client, provider)

    response = client.post("/api/v1/bookings", json=booking_payload(TOMORROW_10_00, TOMORROW_10_30))

    # Degrade-not-fail: the booking is still confirmed even though the write-back failed.
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "accepted"
    assert body["decision"]["outcome"] == "accepted"
    # The decision records that the sync degraded (provider was asked, it failed).
    assert body["decision"]["calendar_synced"] is False

    # The failure is audited as a sync failure, not dropped.
    types = _audit_types(client, database)
    assert "booking.calendar_sync_failed" in types
    # The event never reached the provider.
    assert provider.events("default") == {}


def test_the_dashboard_reports_a_successful_sync(client: TestClient, database: Database) -> None:
    # Regression: the operator dashboard used to show only the requester's .ics download
    # link, with no way to tell a real write-back from a silently degraded one — a synced
    # and a failed booking looked identical. The "Calendar" column now surfaces the
    # ``booking.calendar_synced`` / ``booking.calendar_sync_failed`` audit outcome.
    provider = FakeCalendar()
    _install_provider(client, provider)

    client.post("/api/v1/bookings", json=booking_payload(TOMORROW_10_00, TOMORROW_10_30))

    with database.read() as session:
        intents = _load_intents(session)

    assert intents[0]["calendar_sync"] == "synced"


def test_the_dashboard_reports_a_failed_sync(client: TestClient, database: Database) -> None:
    provider = FakeCalendar()
    provider.fail_upsert = True
    _install_provider(client, provider)

    client.post("/api/v1/bookings", json=booking_payload(TOMORROW_10_00, TOMORROW_10_30))

    with database.read() as session:
        intents = _load_intents(session)

    assert intents[0]["calendar_sync"] == "failed"
    # Regression: the audit trail used to store the placeholder "degraded" instead of
    # the provider's own error, so a failed sync was indistinguishable from any other
    # on the dashboard — no way for the operator to tell *why* it failed.
    assert intents[0]["calendar_sync_detail"] == "FakeCalendar is configured to fail upsert"


def test_a_resource_with_no_provider_is_a_silent_no_op(
    client: TestClient, database: Database
) -> None:
    # No provider is installed on the live app (the boot-built registry is empty by
    # default), so the write-back must be a silent no-op.
    registry = client.app.state.calendar_registry  # type: ignore[attr-defined]
    assert registry.provider_for("default") is None

    response = client.post("/api/v1/bookings", json=booking_payload(TOMORROW_10_00, TOMORROW_10_30))

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "accepted"
    # Nothing was synced, so the flag is not True and no sync audit exists.
    assert body["decision"]["calendar_synced"] is False
    assert "booking.calendar_synced" not in _audit_types(client, database)
    assert "booking.calendar_sync_failed" not in _audit_types(client, database)

    with database.read() as session:
        intents = _load_intents(session)
    assert intents[0]["calendar_sync"] is None


# --------------------------------------------------------------------------------
# The public booking form
# --------------------------------------------------------------------------------
#
# Regression: POST /book used to call submit_intent without calendar_registry and
# never called perform_write_back at all, so a resource with a connected provider
# got neither its free/busy checked nor its accepted bookings written back through
# the form — only through the JSON API. The form is a second intake path onto the
# same submit_intent() call (CLAUDE.md §4.2); it must carry the same arguments.


def _form_fields(*, date: str, time: str) -> dict[str, str]:
    return {
        "name": "Alice Example",
        "email": "alice@example.com",
        "phone": "",
        "date": date,
        "time": time,
        "subject": "Form booking",
        "notes": "",
    }


def test_a_provider_busy_slot_is_rejected_through_the_form(client: TestClient) -> None:
    provider = FakeCalendar()
    provider.seed_busy(
        "default",
        datetime(2026, 9, 2, 8, 0, tzinfo=UTC),  # 10:00 Europe/Berlin
        datetime(2026, 9, 2, 9, 0, tzinfo=UTC),  # 11:00 Europe/Berlin
        reason="busy",
    )
    _install_provider(client, provider)

    response = client.post("/book", data=_form_fields(date="2026-09-02", time="10:00"))

    assert response.status_code == 200
    # Jinja2 autoescapes the apostrophe in "resource's" as "&#39;".
    assert "This time cannot be booked" in response.text
    assert "already-scheduled time" in response.text


def test_an_accepted_form_booking_is_written_back_to_the_provider(client: TestClient) -> None:
    provider = FakeCalendar()
    _install_provider(client, provider)

    response = client.post("/book", data=_form_fields(date="2026-09-02", time="10:00"))

    assert response.status_code == 200
    assert "You're booked" in response.text
    assert len(provider.events("default")) == 1


# --------------------------------------------------------------------------------
# Standalone regression
# --------------------------------------------------------------------------------


def test_standalone_booking_behaviour_is_unchanged_by_the_wiring(
    client: TestClient, database: Database
) -> None:
    # The default app has no calendars configured (an empty registry), exactly like an
    # unconfigured standalone instance. A booking behaves as before Phase 9.
    response = client.post("/api/v1/bookings", json=booking_payload(TOMORROW_10_00, TOMORROW_10_30))

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "accepted"
    assert body["decision"]["outcome"] == "accepted"
    assert body["decision"]["code"] == "ACCEPTED"

    # The audit trail is exactly the three pre-Phase-9 events, in order.
    assert _audit_types(client, database) == [
        "intent.received",
        "intent.accepted",
        "booking.created",
    ]


def test_standalone_availability_is_unchanged_by_the_wiring(
    client: TestClient,
) -> None:
    response = client.get(
        "/api/v1/availability",
        params={"resource_slug": "default", "from": WEDNESDAY_10_00, "to": WEDNESDAY_11_00},
    )

    assert response.status_code == 200
    # A working-day window still lists slots on the grid, calendar-independent.
    assert response.json()["slots"]


# --------------------------------------------------------------------------------------
# The provider is never asked while calon holds its write lock, and never breaks a booking
# --------------------------------------------------------------------------------------


class _LockProbingCalendar(FakeCalendar):
    """Takes calon's write lock itself while answering free/busy.

    If the caller were already inside ``Database.write()`` (``BEGIN IMMEDIATE``), this
    would wait out SQLite's busy timeout and fail. Succeeding proves the provider is asked
    with no write lock held, so a slow provider cannot stall every other booking.
    """

    def __init__(self, database: Database) -> None:
        super().__init__()
        self._database = database
        self.lock_was_free: bool | None = None

    def free_busy(self, resource_slug, window_start_utc, window_end_utc):
        import sqlite3

        # A raw DBAPI connection, so SQLAlchemy's own BEGIN does not get there first.
        connection = self._database.engine.raw_connection()
        try:
            cursor = connection.cursor()
            cursor.execute("PRAGMA busy_timeout=50")
            try:
                cursor.execute("BEGIN IMMEDIATE")
                cursor.execute("ROLLBACK")
                self.lock_was_free = True
            except sqlite3.OperationalError:
                self.lock_was_free = False
            cursor.execute("PRAGMA busy_timeout=5000")
        finally:
            connection.close()
        return super().free_busy(resource_slug, window_start_utc, window_end_utc)


def test_the_provider_is_asked_before_the_write_lock_is_taken(
    client: TestClient, database: Database
) -> None:
    provider = _LockProbingCalendar(database)
    _install_provider(client, provider)

    response = client.post(
        "/api/v1/bookings", json=booking_payload(start=TOMORROW_10_00, end=TOMORROW_10_30)
    )

    assert response.status_code == 201, response.text
    assert provider.lock_was_free is True


def test_the_booking_form_asks_the_provider_before_the_write_lock_too(
    client: TestClient, database: Database
) -> None:
    provider = _LockProbingCalendar(database)
    _install_provider(client, provider)

    response = client.post(
        "/book",
        data={
            "name": "Alice Example",
            "email": "alice@example.com",
            "date": "2026-09-02",
            "time": "14:00",
            "subject": "Lock probe",
        },
    )

    assert "You're booked" in response.text
    assert provider.lock_was_free is True


class _GarbledCalendar(FakeCalendar):
    """A provider that answers, but with something its parser cannot read."""

    def free_busy(self, resource_slug, window_start_utc, window_end_utc):
        raise ValueError("end must be after start")


def test_a_provider_answer_that_cannot_be_parsed_degrades_instead_of_failing(
    client: TestClient,
) -> None:
    _install_provider(client, _GarbledCalendar())

    response = client.post(
        "/api/v1/bookings", json=booking_payload(start=TOMORROW_10_00, end=TOMORROW_10_30)
    )

    # Standalone first (CLAUDE.md §2): calon's own rules still decide.
    assert response.status_code == 201, response.text

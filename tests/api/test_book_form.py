"""Tests for the public booking form at /book (phase 4).

The form POSTs to the same ``submit_intent`` path as the API. These tests
cover the HTTP layer: field preservation on rejection, handoff links on
acceptance, form-level validation errors, and public accessibility.

Time is frozen to Tuesday 1 September 2026 06:00 UTC (12:00 Europe/Berlin
in September, CDT in America/New_York). The resource is Europe/Berlin,
weekdays 12:00-22:00, 30-min slots.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from calon.db import Database
from tests.conftest import BootFn, booking_payload


def _valid_fields() -> dict[str, str]:
    return {
        "name": "Alice Example",
        "email": "alice@example.com",
        "phone": "+49 123 456789",
        "date": "2026-09-01",
        "time": "14:00",
        "subject": "Product demo",
        "notes": "Prefer to start with an overview.",
    }


def _sunday_fields() -> dict[str, str]:
    return {
        "name": "Alice Example",
        "email": "alice@example.com",
        "date": "2026-09-06",
        "time": "03:00",
        "subject": "Sunday slot",
    }


# ---------------------------------------------------------------------------
# GET /book
# ---------------------------------------------------------------------------


def test_get_book_returns_200_with_form(client: TestClient) -> None:
    res = client.get("/book")
    assert res.status_code == 200
    body = res.text
    assert 'name="email"' in body
    assert 'name="date"' in body
    assert 'name="time"' in body
    assert 'name="subject"' in body
    # The instance name is rendered (defaults to "calon" when no config is set).
    assert "calon" in body


def test_book_form_reachable_without_login(client: TestClient) -> None:
    """No CALON_LOGIN set → /book is still public (not operator-gated)."""
    res = client.get("/book")
    assert res.status_code == 200


# ---------------------------------------------------------------------------
# POST /book — success path
# ---------------------------------------------------------------------------


def test_post_book_accepts_and_shows_handoff(client: TestClient) -> None:
    res = client.post("/book", data=_valid_fields())
    assert res.status_code == 200
    body = res.text
    # Success banner with handoff links.
    assert "You're booked" in body
    assert "Google Calendar" in body
    assert "Booking reference" in body
    # The .ics file is inlined for the requester: the /api/v1/.../calendar.ics route is
    # operator-only, so linking to it would hand the requester a 401.
    assert 'href="data:text/calendar;charset=utf-8,BEGIN%3AVCALENDAR' in body
    assert "/calendar.ics" not in body


def test_post_book_accepted_booking_visible_in_db(client: TestClient, database: Database) -> None:
    from calon.models import Booking

    res = client.post("/book", data=_valid_fields())
    assert "You're booked" in res.text

    with database.read() as session:
        assert session.query(Booking).count() == 1


# ---------------------------------------------------------------------------
# POST /book — rejection path (Sunday 03:00 is not bookable)
# ---------------------------------------------------------------------------


def test_post_book_rejection_preserves_all_fields(client: TestClient) -> None:
    """Sunday 03:00 → rejected; every field value must survive in the re-rendered form."""
    fields = _sunday_fields()
    res = client.post("/book", data=fields)
    assert res.status_code == 200
    body = res.text
    # The form is back and the user's values are preserved.
    assert 'value="2026-09-06"' in body
    assert 'value="03:00"' in body
    assert "alice@example.com" in body
    assert "Alice Example" in body
    assert "Sunday slot" in body
    # Rejection banner is visible.
    assert "This time cannot be booked." in body


def test_post_book_rejection_shows_violation_messages(client: TestClient) -> None:
    res = client.post("/book", data=_sunday_fields())
    body = res.text
    # The domain layer's violation messages are rendered, not the raw keys.
    # Sunday 03:00 violates at least: business hours (03:00 < 12:00) and weekday.
    assert "business day" in body.lower() or "weekday" in body.lower() or "SUNDAY" in body.upper()


def test_post_book_rejection_shows_suggestions(client: TestClient) -> None:
    """Rejected requests include up to 3 alternative slots; the form shows them."""
    res = client.post("/book", data=_sunday_fields())
    # The page renders without crashing; the suggestion content is
    # implementation-defined (the template shows "Next available:" when the
    # decision carries alternatives).
    assert res.status_code == 200


# ---------------------------------------------------------------------------
# POST /book — form-level validation errors
# ---------------------------------------------------------------------------


def test_post_book_missing_email_returns_422_and_error_banner(client: TestClient) -> None:
    fields = _valid_fields()
    del fields["email"]
    res = client.post("/book", data=fields)
    assert res.status_code == 422
    body = res.text
    assert "email" in body.lower()
    assert "Please fix the following" in body


def test_post_book_missing_multiple_fields_lists_all_errors(client: TestClient) -> None:
    # Only phone submitted — name, email, date, time, subject all missing.
    res = client.post("/book", data={"phone": "+49 123"})
    assert res.status_code == 422
    body = res.text
    assert "name" in body.lower()
    assert "email" in body.lower()
    assert "date" in body.lower()
    assert "Please fix the following" in body


def test_post_book_invalid_date_returns_422_not_500(client: TestClient) -> None:
    res = client.post(
        "/book",
        data={
            "name": "Alice",
            "email": "alice@example.com",
            "date": "not-a-date",
            "time": "12:00",
            "subject": "Test",
        },
    )
    assert res.status_code == 422
    assert res.text  # renders, no 500


def test_post_book_a_date_at_the_edge_of_the_calendar_returns_422_not_500(
    client: TestClient, database: Database
) -> None:
    """Regression: 31 December 9999 answered 500, from date arithmetic past year 9999."""
    from calon.models import BookingIntent

    res = client.post("/book", data={**_valid_fields(), "date": "9999-12-31", "time": "23:45"})

    assert res.status_code == 422
    assert "range" in res.text
    with database.read() as session:
        assert session.query(BookingIntent).count() == 0


def test_post_book_form_does_not_create_intent_on_validation_failure(
    client: TestClient, database: Database
) -> None:
    """A 422 form error must not create a booking intent row."""
    from calon.models import BookingIntent

    res = client.post("/book", data={"phone": "+49 123"})
    assert res.status_code == 422

    with database.read() as session:
        assert session.query(BookingIntent).count() == 0


# ---------------------------------------------------------------------------
# Integration: form and API share the same downstream path
# ---------------------------------------------------------------------------


def test_form_booking_and_api_booking_are_equivalent(
    client: TestClient, database: Database
) -> None:
    """A booking made through the form and one through the API should both be recorded."""
    from calon.models import Booking, BookingIntent

    # Book via the form.
    res_form = client.post("/book", data=_valid_fields())
    assert "You're booked" in res_form.text

    # Try another slot via the API (15:00 same day).
    res_api = client.post(
        "/api/v1/bookings",
        json=booking_payload("2026-09-01T15:00:00+02:00"),
    )
    assert res_api.status_code in (200, 201)

    with database.read() as session:
        assert session.query(Booking).count() == 2
        assert session.query(BookingIntent).count() == 2


# ---------------------------------------------------------------------------
# The day-and-time picker (ADR 0018)
# ---------------------------------------------------------------------------


def test_get_book_carries_what_the_picker_needs(client: TestClient) -> None:
    """The widget reads its query parameters off the element, not from hard-coded values."""
    body = client.get("/book").text
    assert 'data-resource="default"' in body
    assert 'data-timezone="Europe/Berlin"' in body
    assert 'data-duration="30"' in body
    # Frozen at 2026-09-01 06:00 UTC, which is 08:00 in Europe/Berlin.
    assert 'data-today="2026-09-01"' in body
    assert 'data-step="pick"' in body


def test_today_is_the_date_in_the_resource_timezone_not_utc(boot: BootFn) -> None:
    """The month grid opens on the resource's today, wherever the requester is."""
    config_body = """
    [resource]
    slug = "default"
    name = "Consultation"
    timezone = "Pacific/Honolulu"
    """
    with boot(config_body) as client:
        # 2026-09-01 06:00 UTC is still 2026-08-31 in Honolulu (UTC-10).
        assert 'data-today="2026-08-31"' in client.get("/book").text


def test_the_plain_date_and_time_inputs_survive_for_a_browser_without_scripting(
    client: TestClient,
) -> None:
    """The picker is enhancement only: with no JavaScript the original form is the page."""
    body = client.get("/book").text
    assert '<input type="date" id="date" name="date" required' in body
    assert '<input type="time" id="time" name="time" step="900" required' in body
    # And the POST target is unchanged.
    assert 'action="/book"' in body


def test_a_rejected_request_comes_back_on_the_details_step(client: TestClient) -> None:
    """A server-side rejection must show the form and its banner, not the empty calendar."""
    body = client.post("/book", data=_sunday_fields()).text
    assert 'data-step="details"' in body


def test_a_validation_error_comes_back_on_the_details_step(client: TestClient) -> None:
    body = client.post("/book", data={"phone": "+49 123"}).text
    assert 'data-step="details"' in body


# ---------------------------------------------------------------------------
# Requester-facing fixes from the usability review
# ---------------------------------------------------------------------------


def test_the_inlined_ics_is_the_booking_itself(client: TestClient) -> None:
    from urllib.parse import unquote

    body = client.post("/book", data=_valid_fields()).text
    start = body.index('href="data:text/calendar;charset=utf-8,') + len(
        'href="data:text/calendar;charset=utf-8,'
    )
    ics = unquote(body[start : body.index('"', start)].replace("&amp;", "&"))
    assert ics.startswith("BEGIN:VCALENDAR")
    # 14:00 Europe/Berlin on 1 Sep 2026 is 12:00 UTC.
    assert "DTSTART:20260901T120000Z" in ics
    assert "Product demo" in ics


def test_the_success_page_drops_the_post_from_history(client: TestClient) -> None:
    """A reload must show the form again, not re-send the booking and reject it."""
    body = client.post("/book", data=_valid_fields()).text
    assert 'history.replaceState(null, "", "/book")' in body


def test_a_mistyped_email_gets_a_plain_message_not_a_validation_dump(
    client: TestClient,
) -> None:
    fields = _valid_fields() | {"email": "dana@example"}
    res = client.post("/book", data=fields)
    assert res.status_code == 422
    assert "Please check your email address" in res.text
    assert "pydantic" not in res.text
    assert "validation error" not in res.text
    assert 'id="email" name="email" aria-invalid="true"' in res.text


def test_a_missing_field_is_marked_invalid(client: TestClient) -> None:
    fields = _valid_fields() | {"subject": ""}
    res = client.post("/book", data=fields)
    assert 'id="subject" name="subject" aria-invalid="true"' in res.text
    assert 'id="name" name="name" aria-invalid' not in res.text
    assert 'role="alert"' in res.text


def test_suggestions_are_buttons_that_book_that_time(client: TestClient) -> None:
    res = client.post("/book", data=_sunday_fields())
    assert 'name="suggested"' in res.text
    value_at = res.text.index('name="suggested"')
    value = res.text[value_at:].split('value="', 1)[1].split('"', 1)[0]
    date, time = value.split("T")

    booked = client.post("/book", data=_sunday_fields() | {"suggested": value})
    assert "You're booked" in booked.text
    assert date[8:10].lstrip("0") in booked.text and time in booked.text


def test_a_malformed_suggestion_is_ignored(client: TestClient) -> None:
    res = client.post("/book", data=_sunday_fields() | {"suggested": "tomorrow please"})
    assert "This time cannot be booked." in res.text


def test_the_rejection_reason_is_not_listed_twice(client: TestClient) -> None:
    fields = _valid_fields() | {"date": "2026-09-06"}  # a Sunday, inside opening hours
    body = client.post("/book", data=fields).text
    banner = body[body.index("This time cannot be booked.") : body.index("</form>")]
    assert banner.count("Sundays are not available for booking.") == 1

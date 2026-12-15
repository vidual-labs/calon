"""POST /api/v1/{source_slug} — the one endpoint every external source submits to.

The flow (``docs/external-intake.md``, ADR 0005):

1. Look up the source by slug. A source the operator did not enable receives ``404``
   with a constant body — probing which slugs are alive is not an oracle (ADR 0012).
2. ``adapter.verify`` — HMAC-SHA256 over the raw body plus a replay window checked
   against the instant the route supplies (``CLAUDE.md`` §4.1 — the route reads the
   clock once and passes it down). A failure is ``401`` and is logged as
   ``intake.rejected_signature``.
3. ``adapter.parse`` — the provider shape becomes the canonical booking intent.
   A failure is ``400`` and is logged as ``intake.rejected_parse``.
4. Idempotency (ADR 0005, §Idempotency): when the request resolves to an idempotency
   key that is already recorded for this source, the **stored original response** is
   returned with ``200`` and ``Idempotent-Replay: true`` — the rules are not
   re-evaluated, and no second booking is created. A retry cannot turn yesterday's
   rejection into today's acceptance.
5. Otherwise the request runs through ``booking_service.submit_intent`` — the single
   downstream path (``CLAUDE.md`` §4.2).
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

from calon.api.deps import CalendarRegistryDep, DatabaseDep, SettingsDep, get_source_registry
from calon.calendars import CalendarProviderRegistry
from calon.clock import utcnow
from calon.db import Database
from calon.intake.external import IntakeRequest, SourceRegistry
from calon.intake.signature import IntakeAuthError, IntakeParseError, resolve_idempotency_key
from calon.models import Booking, BookingIntent
from calon.schemas import BookingOut, BookingResponse, DecisionOut
from calon.services import booking_service, intake_read

from . import _calendar_writeback

__all__ = ["router"]

log = logging.getLogger("calon.api.intake")

router = APIRouter(tags=["intake"])

#: The boot-built source registry, injected per request.
RegistryDep = Annotated[SourceRegistry, Depends(get_source_registry)]


@router.post("/{source_slug}", status_code=200, include_in_schema=True)
async def intake(
    request: Request,
    source_slug: str,
    response: Response,
    registry: RegistryDep,
    database: DatabaseDep,
    calendar_registry: CalendarRegistryDep,
    settings: SettingsDep,
) -> Any:
    """One endpoint serves every registered source (``docs/external-intake.md``).

    The raw body is read **before** any adapter is consulted, because the signature
    covers the exact bytes on the wire (ADR 0005) — re-serializing first would change
    them. The instant is read **once** and handed to both the signature check and the
    rule evaluation, which is what keeps the replay-window decision and the scheduling
    decision consistent for a request that sits inside the window.

    Everything after the body read is blocking work — SQLite, and possibly a calendar
    provider over the network — so it runs in the threadpool rather than on the event
    loop, where it would stall every other request the process is serving.
    """
    body = await request.body()
    headers = {k.lower(): v for k, v in request.headers.items()}
    return await run_in_threadpool(
        _handle,
        IntakeRequest(source_slug=source_slug, raw_body=body, headers=headers),
        response=response,
        registry=registry,
        database=database,
        calendar_registry=calendar_registry,
        instance_host=settings.instance_host,
    )


def _handle(
    intent_request: IntakeRequest,
    *,
    response: Response,
    registry: SourceRegistry,
    database: Database,
    calendar_registry: CalendarProviderRegistry,
    instance_host: str,
) -> Any:
    source_slug = intent_request.source_slug
    headers = intent_request.headers
    body = intent_request.raw_body
    now = utcnow()

    adapter = registry.get(source_slug)
    if adapter is None:
        # Constant for every unenabled slug — the same body for a typo and for a
        # slug the operator configured but left disabled, so the response is not a
        # probe oracle (ADR 0012).
        log.info("intake.404 source=%s (not enabled here)", source_slug)
        return JSONResponse({"detail": "source not configured on this instance"}, status_code=404)

    # --- verify ---------------------------------------------------------------
    try:
        adapter.verify(intent_request, now=now)
    except IntakeAuthError as exc:
        log.warning("intake.rejected_signature source=%s detail=%s", source_slug, exc)
        return JSONResponse({"detail": "unauthorized request"}, status_code=401)

    # --- parse ----------------------------------------------------------------
    try:
        intent = adapter.parse(intent_request)
    except IntakeParseError as exc:
        log.warning("intake.rejected_parse source=%s detail=%s", source_slug, exc)
        return JSONResponse({"detail": str(exc)}, status_code=400)

    # --- idempotent replay ----------------------------------------------------
    key = resolve_idempotency_key(headers.get("idempotency-key"), intent.source_ref)
    if key is not None:
        replay = _replay(database, source=source_slug, idempotency_key=key, response=response)
        if replay is not None:
            return replay

    # --- fresh evaluation -----------------------------------------------------
    try:
        # Asked before the write lock is taken (ADR 0009): a slow provider must not make
        # every other booking wait on SQLite's lock.
        free_busy = booking_service.fetch_free_busy(
            database, intent, now=now, calendar_registry=calendar_registry
        )
        with database.write() as session:
            submission = booking_service.submit_intent(
                session,
                intent,
                source=source_slug,
                now=now,
                raw_payload=_decode_json(body),
                idempotency_key=key,
                instance_host=instance_host,
                free_busy=free_busy,
            )
    except booking_service.InstantOutOfRangeError as exc:
        # A parse-level problem in all but name: the payload mapped onto an intent whose
        # instants cannot be judged. Same 400 as any other unusable payload.
        log.warning("intake.rejected_parse source=%s detail=%s", source_slug, exc)
        return JSONResponse({"detail": str(exc)}, status_code=400)
    except IntegrityError:
        # A concurrent retry with the same key committed first: both requests passed the
        # replay check above before either had written. The write block has rolled back
        # by now, so the winner's row is read from a fresh session and its stored outcome
        # returned, exactly as a normal replay would.
        replay = (
            _replay(database, source=source_slug, idempotency_key=key, response=response)
            if key is not None
            else None
        )
        if replay is None:
            raise
        return replay

    # Post-commit calendar write-back (ADR 0009). Runs *after* the write session has
    # closed so an unreachable provider never holds the DB lock. A provider failure is
    # audited as ``booking.calendar_sync_failed`` and the response is unchanged.
    if submission.booking is not None:
        with database.read() as session:
            intent_row = session.get(BookingIntent, submission.intent_id)
        if intent_row is not None:
            synced = _calendar_writeback.perform_write_back(
                database,
                calendar_registry,
                booking=submission.booking,
                intent=intent_row,
                now=now,
            )
            if synced is not None:
                submission = replace(
                    submission,
                    decision=submission.decision.with_calendar_synced(synced),
                )

    return _fresh_response(submission, intent.timezone)


def _replay(
    database: Database, *, source: str, idempotency_key: str, response: Response
) -> BookingResponse | None:
    """The stored outcome for this (source, key) pair, marked as a replay; ``None`` if new.

    The structured decision was serialized to ``decision_json`` at evaluation time
    (``booking_service._record_outcome``), and the replay returns exactly that value —
    including suggestions — without re-deriving it. A retry cannot turn yesterday's
    rejection into today's acceptance.
    """
    with database.read() as session:
        stored = intake_read.load_intent_by_source_idempotency(
            session, source=source, idempotency_key=idempotency_key
        )
        if stored is None:
            return None
        log.info(
            "intake.replayed source=%s key=%s intent_id=%s", source, idempotency_key, stored.id
        )
        if stored.decision_json is None:
            raise RuntimeError(
                "stored intent has no serialized decision; re-send the request with a "
                "fresh idempotency key, or apply migration 0002"
            )
        booking_row: Booking | None = (
            session.query(Booking).filter_by(intent_id=stored.id).first()
            if stored.status == "accepted"
            else None
        )
        booking: BookingOut | None = None
        if booking_row is not None:
            booking = BookingOut.of(
                id=booking_row.id,
                start_utc=booking_row.start_utc,
                end_utc=booking_row.end_utc,
                status=booking_row.status,
                timezone=stored.requester_timezone,
            )
        response.headers["Idempotent-Replay"] = "true"
        return BookingResponse(
            intent_id=stored.id,
            status=stored.status,
            decision=DecisionOut.model_validate(stored.decision_json),
            booking=booking,
        )


# --------------------------------------------------------------------------------------
# Response assembly
# --------------------------------------------------------------------------------------


def _fresh_response(submission: booking_service.Submission, timezone: str) -> JSONResponse:
    """Assemble the response for a request the route just evaluated (HTTP 201 — new resource)."""
    booking: BookingOut | None = None
    if submission.booking is not None:
        booking = BookingOut.of(
            id=submission.booking.id,
            start_utc=submission.booking.start_utc,
            end_utc=submission.booking.end_utc,
            status="confirmed",
            timezone=timezone,
        )
    body = BookingResponse(
        intent_id=submission.intent_id,
        status=submission.status,
        decision=DecisionOut.of(submission.decision),
        booking=booking,
    )
    return JSONResponse(body.model_dump(mode="json"), status_code=201)


# --------------------------------------------------------------------------------------
# Decodes
# --------------------------------------------------------------------------------------


def _decode_json(body: bytes) -> dict[str, Any] | None:
    """The raw payload to keep alongside the intent, or ``None`` when it is not JSON."""
    try:
        decoded: Any = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return decoded if isinstance(decoded, dict) else None

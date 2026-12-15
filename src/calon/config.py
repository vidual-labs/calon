"""Runtime settings and the operator's scheduling rules.

Two sources, with a deliberate split:

- **Environment** (``.env``, ``CALON_*``) carries runtime concerns: where the database
  lives, the public URL, the log level. Read into :class:`Settings`.
- **``config/calon.toml``** carries the scheduling rules: the resource, its availability
  policy, and its blackout periods. Read into :class:`OperatorConfig`.

The TOML file is the source of truth for the rules — the database rows are a projection of
it, refreshed at startup (see ``docs/adr/0008-operator-config-is-toml-authoritative.md``).

Both are optional. calon is standalone first (``CLAUDE.md`` §2): with no ``.env`` and no
``config/calon.toml`` at all it boots on the defaults below, which match the shipped
``config/calon.example.toml``.

Where the file *is* present, it is read strictly. An unrecognised key is an error rather
than a shrug, because the failure mode of ignoring it is an operator who believes they
closed Saturdays and finds out otherwise from a requester.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, time, timedelta
from datetime import date as date_cls
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from calon.domain import AvailabilityPolicy, BlackoutPeriod, Resource
from calon.domain.availability import zone

__all__ = [
    "CalendarConfig",
    "CalendarProviderConfig",
    "ConfigError",
    "OperatorConfig",
    "Settings",
    "SourceConfig",
    "load_operator_config",
]


class ConfigError(ValueError):
    """The operator configuration file could not be understood.

    Raised at startup, never mid-request: a misconfigured instance should refuse to boot
    rather than turn a typo into a rejected booking.
    """


# --------------------------------------------------------------------------------------
# Runtime settings
# --------------------------------------------------------------------------------------


class Settings(BaseSettings):
    """Runtime settings, read from the environment and ``.env``."""

    model_config = SettingsConfigDict(
        env_prefix="CALON_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    db_path: Path = Path("./data/calon.db")
    base_url: str = "http://localhost:8000"
    instance_host: str = "localhost"
    config_path: Path | None = Path("./config/calon.toml")
    log_level: str = "INFO"
    docs_enabled: bool = True

    #: The operator's login. Set via ``CALON_LOGIN``. This is the single key that gates
    #: the operator web panel and every endpoint that returns personal data (notably the
    #: ``.ics`` handoff). It is **required** when any personal-data endpoint is reached;
    #: the instance still boots and the public booking flow still works without it, but
    #: login-gated routes return ``HTTPError`` (401/503) until it is set.
    login: str = ""
    #: Optional shared ``API key`` for programmatic access to the operator endpoints
    #: (``Authorization: Bearer <CALON_API_KEY>``). Set via ``CALON_API_KEY``. When unset,
    #: the operator endpoints fall back to the cookie login from :attr:`login` and the
    #: Bearer path is disabled. This is what an external system or a ``curl`` from the
    #: operator's laptop uses.
    api_key: str | None = None
    #: How long an operator web session lives before it requires re-login.
    session_ttl_hours: int = 12
    #: Encrypts the calendar secrets stored in ``calon.db`` (ADR 0019). Set via
    #: ``CALON_SECRET_KEY``: 32 random bytes, base64-encoded (``openssl rand -base64 32``).
    #: Optional for booking; required before the dashboard will store a calendar secret.
    secret_key: str | None = None
    #: The key being rotated out (``CALON_SECRET_KEY_PREVIOUS``). Values sealed with it stay
    #: readable and are re-encrypted under :attr:`secret_key` at startup.
    secret_key_previous: str | None = None

    @field_validator("config_path", mode="before")
    @classmethod
    def _blank_path_is_none(cls, value: Any) -> Any:
        """Treat ``CALON_CONFIG_PATH=""`` as "no operator config", not as the CWD.

        CI's standalone job sets exactly that to prove calon runs with nothing configured.
        """
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def database_url(self) -> str:
        return f"sqlite+pysqlite:///{self.db_path}"


# --------------------------------------------------------------------------------------
# Operator configuration
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CalendarConfig:
    """How an accepted booking is described in the calendar handoff (phase 3)."""

    event_title: str = "Consultation with {requester_name}"
    location: str = ""
    organizer_name: str = ""
    organizer_email: str = ""


# --------------------------------------------------------------------------------------
# [sources.<slug>] — external intake framework (ADR 0005; security details in ADR 0012)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SourceConfig:
    """One configured external source, as the operator wrote it in ``[sources.<slug>]``.

    Deliberately *not* the same type as
    :class:`calon.intake.signature.SourceConfig` — that one is the per-adapter runtime
    value object, with a resolved window, that the adapters receive. This one is the
    operator-facing shape, straight out of the file. The ``_sources`` reader below is
    the single place that knows both, and every per-source invariant is checked here,
    at startup (never mid-request).

    ``enabled`` defaults to ``True``: a table with a non-empty ``secret`` is presumed to
    be meant to serve traffic. An operator who wants to configure a source now and only
    turn it on later (e.g. while the adapter module is still under review) sets
    ``enabled = false`` — that is the only way a source does not serve traffic, and it
    is also the way to keep an old source's config around for reference after one is
    retired.
    """

    slug: str
    secret: str
    resource_slug: str = "default"
    timestamp_window_seconds: int = 300
    enabled: bool = True
    fields: dict[str, dict[str, str]] | None = None


#: Slugs an external source may not use. ``POST /api/v1/<slug>`` would be shadowed by
#: calon's own routes for the first two, and ``native`` is the source name the booking
#: form and the native API record their intents under.
_RESERVED_SOURCE_SLUGS = frozenset({"availability", "bookings", "native"})


def _sources(path: Path, raw: dict[str, Any]) -> dict[str, SourceConfig]:
    """Parse the ``[sources.<slug>]`` block into validated per-source configs.

    The top-level ``[sources]`` table is the only one with a free-form subkey per source,
    which is why the :func:`_reject_unknown` call at the top of :func:`load_operator_config`
    does not apply here: the slug is the operator's choice and is a valid TOML key, so it
    is already constrained by the TOML grammar, and the per-source invariants are checked
    by this function specifically.
    """
    sources_raw = raw.get("sources", {})
    if not isinstance(sources_raw, dict):
        raise ConfigError(f"{path}: [sources] must be a table of per-source tables")

    sources: dict[str, SourceConfig] = {}
    for slug, entry in sources_raw.items():
        if not isinstance(entry, dict):
            raise ConfigError(f"{path}: [sources.{slug}] must be a table")
        if slug in _RESERVED_SOURCE_SLUGS:
            raise ConfigError(
                f"{path}: [sources.{slug}] uses a reserved name; "
                f"{', '.join(sorted(_RESERVED_SOURCE_SLUGS))} are taken by calon itself "
                "(the native API routes and the native intake source). Pick another slug."
            )

        allowed = frozenset(
            {"secret", "resource_slug", "timestamp_window_seconds", "enabled", "fields"}
        )
        _reject_unknown(path, f"sources.{slug}", entry, allowed)

        label = f"[sources.{slug}] "
        secret = entry.get("secret")
        if not isinstance(secret, str) or not secret:
            raise ConfigError(
                f"{path}: {label}secret is required and must be a non-empty string; "
                f'generate one with: uv run python -c "import secrets; '
                f'print(secrets.token_hex(32))"'
            )
        if "resource_slug" in entry and not isinstance(entry["resource_slug"], str):
            raise ConfigError(f"{path}: {label}resource_slug must be a string")
        if "timestamp_window_seconds" in entry:
            window = _int(path, entry, "timestamp_window_seconds", 300)
            if window <= 0:
                raise ConfigError(f"{path}: {label}timestamp_window_seconds must be > 0")
        else:
            window = 300
        if "enabled" in entry and not isinstance(entry["enabled"], bool):
            raise ConfigError(f"{path}: {label}enabled must be true or false")
        enabled = entry.get("enabled", True)

        fields_raw = entry.get("fields")
        if fields_raw is not None:
            if not isinstance(fields_raw, dict):
                raise ConfigError(f"{path}: {label}fields must be a table of per-field tables")
            for form_id, field_entry in fields_raw.items():
                if not isinstance(field_entry, dict):
                    raise ConfigError(f"{path}: {label}fields.{form_id} must be a table")
                for key, val in field_entry.items():
                    if not isinstance(val, str):
                        raise ConfigError(f"{path}: {label}fields.{form_id}.{key} must be a string")
        sources[slug] = SourceConfig(
            slug=slug,
            secret=secret,
            resource_slug=entry.get("resource_slug", "default"),
            timestamp_window_seconds=window,
            enabled=enabled,
            fields=fields_raw if fields_raw is not None else None,
        )
    return sources


# --------------------------------------------------------------------------------------
# [calendars.<resource_slug>] — optional per-resource calendar sync (ADR 0009)
# --------------------------------------------------------------------------------------
#
# Mirrors ``[sources.<slug>]``: one table per resource, keyed by the resource slug the
# operator wants to connect to a real calendar (Google or Microsoft 365). Absence of the
# table for a resource is the default and is the *only* way a resource has no provider —
# CLAUDE.md §2 (a resource with no provider configured behaves exactly as today).
#
# The operator-facing shape carries only what the config file legitimately holds: which
# provider, which calendar, the calendar id on the provider side, and (optionally) an
# already-obtained refresh token for bootstrapping when the operator has not yet connected
# through the dashboard. For Google, a resource can instead (or additionally) be connected
# via the operator dashboard's "Connect with Google" button, which stores its own refresh
# token in the ``calendar_credential`` table and takes precedence over this file's value
# (ADR 0014). This dataclass is the operator-facing shape, parsed at startup (never
# mid-request), and the per-calendar invariants are checked here so a misconfigured
# provider fails the boot, not a later booking.


KNOWN_CALENDAR_PROVIDERS = frozenset({"google", "microsoft", "ics"})

#: Providers that authenticate with an OAuth app. ``ics`` deliberately does not: a
#: published feed URL *is* the credential, which is the whole point of ADR 0017.
OAUTH_CALENDAR_PROVIDERS = frozenset({"google", "microsoft"})


@dataclass(frozen=True, slots=True)
class CalendarProviderConfig:
    """One configured calendar provider for a resource, as the operator wrote it.

    ``slug`` is the resource slug this provider serves, so :func:`CalendarProviderRegistry
    .provider_for` looks it up. ``provider`` narrows the operator's choice to the
    provider names the instance supports (``google`` or ``microsoft`` today); any other
    name is a startup error because the operator's config is not the right place to learn
    about a typo (CLAUDE.md: read the config strictly, never shrug).

    ``calendar_id`` is the provider-side calendar (e.g. Google Calendar's
    ``primary`` or a specific id) to read free/busy from and to write events into; it
    defaults to ``primary`` for both providers.

    ``enabled`` defaults to ``True`` so a configured provider starts serving on boot. The
    only way a provider is *not* built is to omit the ``[calendars.<slug>]`` table for
    that resource; ``enabled = false`` is a soft-disable that preserves the config for
    later re-enable (mirroring :class:`SourceConfig.enabled`).

    ``refresh_token`` is optional and operator-facing: it seeds the provider's token
    store on boot for the out-of-band setup (ADR 0013) — obtain it once, outside calon,
    and paste it in. For Google, the operator dashboard's "Connect with Google" button
    (ADR 0014) is the alternative to this field: it stores its own refresh token in the
    ``calendar_credential`` table, which takes precedence over this file's value at boot
    and, unlike this field, is kept up to date automatically when the provider rotates the
    token. A resource with neither a connected credential nor this field set has no
    working sync until one of the two is provided.

    ``feed_url`` belongs to ``provider = "ics"`` alone: a published ICS URL, read-only,
    needing no OAuth app at all (ADR 0017). For that provider ``client_id``,
    ``client_secret``, and ``refresh_token`` are all unused, and the boot check below
    requires the URL instead of the credential pair.

    ``client_id``/``client_secret`` are the OAuth app credentials from the provider's
    developer console (a Google Cloud OAuth client, or an Azure AD app registration) —
    distinct from ``refresh_token``, which is the per-resource grant. Both are required
    for the provider to refresh its access token at all (ADR 0013's
    :class:`calon.calendars.oauth.OAuthCredentials`); left blank, every refresh is
    rejected by the provider and the resource silently degrades to Calon-only
    availability (CLAUDE.md §2 — never a refused booking, but also never a working
    sync until these are set).
    """

    slug: str
    provider: str
    calendar_id: str = "primary"
    enabled: bool = True
    refresh_token: str = ""
    client_id: str = ""
    client_secret: str = ""
    #: The published ICS URL, for ``provider = "ics"`` only (ADR 0017). Required for
    #: that provider and meaningless for the others, which authenticate instead.
    feed_url: str = ""
    #: The resource's IANA timezone, carried so a provider that must interpret
    #: zone-less values (an ICS feed's all-day events) reads them the way the operator
    #: means them. Set by the wiring from ``[resource] timezone``; never written by hand.
    timezone: str = "UTC"


def _calendars(path: Path, raw: dict[str, Any]) -> dict[str, CalendarProviderConfig]:
    """Parse the ``[calendars.<resource_slug>]`` block into validated per-resource configs.

    The section is parsed at startup (never mid-request) exactly like ``_sources`` so that
    an operator who sets up a sync now and only wires up the provider later (e.g. while the
    adapter module is still under review) can keep an ``enabled = false`` table around for
    reference. A resource with no ``[calendars.<slug>]`` table has no provider (the
    CLAUDE.md §2 default).
    """
    calendars_raw = raw.get("calendars", {})
    if not isinstance(calendars_raw, dict):
        raise ConfigError(f"{path}: [calendars] must be a table of per-resource tables")

    calendars: dict[str, CalendarProviderConfig] = {}
    for slug, entry in calendars_raw.items():
        if not isinstance(entry, dict):
            raise ConfigError(f"{path}: [calendars.{slug}] must be a table")

        allowed = frozenset(
            {
                "provider",
                "calendar_id",
                "enabled",
                "refresh_token",
                "client_id",
                "client_secret",
                "feed_url",
            }
        )
        _reject_unknown(path, f"calendars.{slug}", entry, allowed)

        label = f"[calendars.{slug}] "

        if "provider" not in entry:
            raise ConfigError(f"{path}: {label}provider is required ('google' or 'microsoft')")
        provider = entry["provider"]
        if not isinstance(provider, str) or provider not in KNOWN_CALENDAR_PROVIDERS:
            names = ", ".join(sorted(KNOWN_CALENDAR_PROVIDERS))
            raise ConfigError(f"{path}: {label}provider must be one of: {names}")
        if "calendar_id" in entry and not isinstance(entry["calendar_id"], str):
            raise ConfigError(f"{path}: {label}calendar_id must be a string")
        if "enabled" in entry and not isinstance(entry["enabled"], bool):
            raise ConfigError(f"{path}: {label}enabled must be true or false")
        if "refresh_token" in entry and not isinstance(entry["refresh_token"], str):
            raise ConfigError(f"{path}: {label}refresh_token must be a string")
        if "client_id" in entry and not isinstance(entry["client_id"], str):
            raise ConfigError(f"{path}: {label}client_id must be a string")
        if "client_secret" in entry and not isinstance(entry["client_secret"], str):
            raise ConfigError(f"{path}: {label}client_secret must be a string")
        if "feed_url" in entry and not isinstance(entry["feed_url"], str):
            raise ConfigError(f"{path}: {label}feed_url must be a string")

        enabled = entry.get("enabled", True)
        client_id = entry.get("client_id", "")
        client_secret = entry.get("client_secret", "")
        feed_url = entry.get("feed_url", "")
        if provider == "ics":
            if enabled and not feed_url:
                raise ConfigError(
                    f'{path}: {label}feed_url is required when provider = "ics" and '
                    "enabled = true; publish the calendar from its own settings and paste "
                    "the secret ICS address here, or set enabled = false"
                )
            if not feed_url.startswith(("http://", "https://")) and feed_url:
                raise ConfigError(f"{path}: {label}feed_url must be an http:// or https:// URL")
        elif enabled and (not client_id or not client_secret):
            # Both are required for the provider to ever refresh an access token at
            # all (ADR 0013) — an enabled provider missing either can never actually
            # sync, so this fails the boot rather than degrading silently forever.
            raise ConfigError(
                f"{path}: {label}client_id and client_secret are both required when "
                "enabled = true; get them from the provider's developer console "
                "(a Google Cloud OAuth client, or an Azure AD app registration), or "
                "set enabled = false"
            )

        calendars[slug] = CalendarProviderConfig(
            slug=slug,
            provider=provider,
            calendar_id=entry.get("calendar_id", "primary"),
            enabled=enabled,
            refresh_token=entry.get("refresh_token", ""),
            client_id=client_id,
            client_secret=client_secret,
            feed_url=feed_url,
        )
    return calendars


@dataclass(frozen=True, slots=True)
class OperatorConfig:
    """Everything the operator decides, resolved into the domain's own value objects."""

    instance_name: str = "calon"
    instance_timezone: str = "Europe/Berlin"
    resource_name: str = "Consultation"
    resource: Resource = field(
        default_factory=lambda: Resource(slug="default", timezone="Europe/Berlin")
    )
    policy: AvailabilityPolicy = field(
        default_factory=lambda: AvailabilityPolicy(
            timezone="Europe/Berlin",
            allowed_weekdays=frozenset({0, 1, 2, 3, 4}),
            window_start=time(9, 0),
            window_end=time(17, 0),
            default_duration_min=30,
            slot_granularity_min=15,
            min_notice_min=120,
            max_advance_days=60,
            buffer_before_min=0,
            buffer_after_min=15,
            max_bookings_per_day=None,
        )
    )
    blackouts: tuple[BlackoutPeriod, ...] = ()
    calendar: CalendarConfig = field(default_factory=CalendarConfig)
    sources: dict[str, SourceConfig] = field(default_factory=dict)
    calendars: dict[str, CalendarProviderConfig] = field(default_factory=dict)


_INSTANCE_KEYS = frozenset({"name", "timezone"})
_RESOURCE_KEYS = frozenset({"slug", "name", "timezone"})
_AVAILABILITY_KEYS = frozenset(
    {
        "allowed_weekdays",
        "window_start",
        "window_end",
        "default_duration_min",
        "slot_granularity_min",
        "min_notice_min",
        "max_advance_days",
        "buffer_before_min",
        "buffer_after_min",
        "max_bookings_per_day",
    }
)
_BLACKOUT_KEYS = frozenset({"date", "start", "end", "reason"})
_CALENDAR_KEYS = frozenset({"event_title", "location", "organizer_name", "organizer_email"})
# ``[sources]`` is read by the external intake framework; see :func:`_sources` for the
# per-source invariants. The section is parsed at startup (never mid-request) and an
# operator can configure a source here before its adapter module is added, because
# ``SourceRegistry.from_config`` only wires the sources the adapter package implements
# and leaves the rest disabled.
_TOP_LEVEL_KEYS = frozenset(
    {"instance", "resource", "availability", "blackout", "calendar", "sources", "calendars"}
)


def load_operator_config(path: Path | None) -> OperatorConfig:
    """Read the operator's rules, falling back to the built-in defaults.

    A missing file is not an error: a fresh clone that has not copied
    ``config/calon.example.toml`` yet still boots, on the same rules that file documents.
    A file that exists but cannot be understood *is* an error.
    """
    if path is None or not path.is_file():
        return OperatorConfig()

    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc

    try:
        _reject_unknown(path, "", raw, _TOP_LEVEL_KEYS)

        instance = _table(path, raw, "instance", _INSTANCE_KEYS)
        resource_raw = _table(path, raw, "resource", _RESOURCE_KEYS)
        availability = _table(path, raw, "availability", _AVAILABILITY_KEYS)
        calendar = _table(path, raw, "calendar", _CALENDAR_KEYS)

        defaults = OperatorConfig()
        resource_tz = _str(path, resource_raw, "timezone", defaults.resource.timezone)

        resource = Resource(
            slug=_str(path, resource_raw, "slug", defaults.resource.slug),
            timezone=resource_tz,
        )
        policy = _policy(path, availability, resource_tz, defaults.policy)

        instance_tz = _str(path, instance, "timezone", defaults.instance_timezone)
        # Not read by any rule, but the file promises an IANA name here like everywhere
        # else; accepting a typo silently would be the shrug this loader refuses.
        zone(instance_tz)

        return OperatorConfig(
            instance_name=_str(path, instance, "name", defaults.instance_name),
            instance_timezone=instance_tz,
            resource_name=_str(path, resource_raw, "name", defaults.resource_name),
            resource=resource,
            policy=policy,
            blackouts=_blackouts(path, raw.get("blackout", []), resource_tz),
            calendar=CalendarConfig(
                event_title=_str(path, calendar, "event_title", defaults.calendar.event_title),
                location=_str(path, calendar, "location", defaults.calendar.location),
                organizer_name=_str(path, calendar, "organizer_name", ""),
                organizer_email=_str(path, calendar, "organizer_email", ""),
            ),
            sources=_sources(path, raw),
            calendars={
                slug: replace(cfg, timezone=resource_tz)
                for slug, cfg in _calendars(path, raw).items()
            },
        )
    except ConfigError:
        raise
    except ValueError as exc:
        raise ConfigError(f"{path}: {exc}") from exc


# --------------------------------------------------------------------------------------
# Section readers
# --------------------------------------------------------------------------------------


def _policy(
    path: Path,
    raw: dict[str, Any],
    resource_tz: str,
    defaults: AvailabilityPolicy,
) -> AvailabilityPolicy:
    limit = raw.get("max_bookings_per_day", defaults.max_bookings_per_day)
    if limit is not None and not isinstance(limit, int):
        raise ConfigError(f"{path}: availability.max_bookings_per_day must be a whole number")

    return AvailabilityPolicy(
        timezone=resource_tz,
        allowed_weekdays=_weekdays(path, raw, defaults.allowed_weekdays),
        window_start=_time(path, raw, "window_start", defaults.window_start),
        window_end=_time(path, raw, "window_end", defaults.window_end),
        default_duration_min=_int(path, raw, "default_duration_min", defaults.default_duration_min),
        slot_granularity_min=_int(path, raw, "slot_granularity_min", defaults.slot_granularity_min),
        min_notice_min=_int(path, raw, "min_notice_min", defaults.min_notice_min),
        max_advance_days=_int(path, raw, "max_advance_days", defaults.max_advance_days),
        buffer_before_min=_int(path, raw, "buffer_before_min", defaults.buffer_before_min),
        buffer_after_min=_int(path, raw, "buffer_after_min", defaults.buffer_after_min),
        max_bookings_per_day=limit,
    )


def _blackouts(path: Path, raw: Any, resource_tz: str) -> tuple[BlackoutPeriod, ...]:
    """Resolve every blackout into one shape: an aware UTC half-open interval.

    A whole-day entry becomes local midnight to the next local midnight, so the rule that
    checks blackouts never has to special-case "is this one a whole day".
    """
    if not isinstance(raw, list):
        raise ConfigError(f"{path}: [[blackout]] must be a list of tables")

    tz = ZoneInfo(resource_tz)
    periods: list[BlackoutPeriod] = []

    for index, entry in enumerate(raw):
        label = f"blackout[{index}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{path}: {label} must be a table")
        _reject_unknown(path, label, entry, _BLACKOUT_KEYS)

        reason = _str(path, entry, "reason", "")
        has_day = "date" in entry
        has_span = "start" in entry or "end" in entry

        if has_day == has_span:
            raise ConfigError(
                f"{path}: {label} needs either `date` for a whole day, "
                "or both `start` and `end` for part of one"
            )

        if has_day:
            day = _date(path, entry["date"], f"{label}.date")
            starts = datetime.combine(day, time(0, 0), tzinfo=tz)
            ends = datetime.combine(day + timedelta(days=1), time(0, 0), tzinfo=tz)
        else:
            if "start" not in entry or "end" not in entry:
                raise ConfigError(f"{path}: {label} needs both `start` and `end`")
            starts = _local_datetime(path, entry["start"], f"{label}.start", tz)
            ends = _local_datetime(path, entry["end"], f"{label}.end", tz)

        try:
            periods.append(
                BlackoutPeriod(
                    starts_at_utc=starts.astimezone(UTC),
                    ends_at_utc=ends.astimezone(UTC),
                    reason=reason,
                )
            )
        except ValueError as exc:
            raise ConfigError(f"{path}: {label}: {exc}") from exc

    return tuple(periods)


# --------------------------------------------------------------------------------------
# Scalar readers — each reports the file and the key, because a config error is read by
# an operator at 2am, not by the person who wrote the parser.
# --------------------------------------------------------------------------------------


def _table(path: Path, raw: dict[str, Any], name: str, allowed: frozenset[str]) -> dict[str, Any]:
    section = raw.get(name, {})
    if not isinstance(section, dict):
        raise ConfigError(f"{path}: [{name}] must be a table")
    _reject_unknown(path, name, section, allowed)
    return section


def _reject_unknown(path: Path, section: str, raw: dict[str, Any], allowed: frozenset[str]) -> None:
    unknown = sorted(set(raw) - allowed)
    if unknown:
        where = f"[{section}]" if section else "the top level"
        raise ConfigError(
            f"{path}: unrecognised {'key' if len(unknown) == 1 else 'keys'} in {where}: "
            f"{', '.join(unknown)}"
        )


def _str(path: Path, raw: dict[str, Any], key: str, default: str) -> str:
    value = raw.get(key, default)
    if not isinstance(value, str):
        raise ConfigError(f"{path}: {key} must be a string")
    return value


def _int(path: Path, raw: dict[str, Any], key: str, default: int) -> int:
    value = raw.get(key, default)
    # bool is an int in Python, and `min_notice_min = true` is not a notice period.
    if not isinstance(value, int) or isinstance(value, bool):
        raise ConfigError(f"{path}: {key} must be a whole number")
    return value


def _weekdays(path: Path, raw: dict[str, Any], default: frozenset[int]) -> frozenset[int]:
    value = raw.get("allowed_weekdays")
    if value is None:
        return default
    if not isinstance(value, list) or not all(
        isinstance(day, int) and not isinstance(day, bool) for day in value
    ):
        raise ConfigError(f"{path}: allowed_weekdays must be a list of whole numbers, 0-6")
    return frozenset(value)


def _time(path: Path, raw: dict[str, Any], key: str, default: time) -> time:
    """Accept ``"09:00"`` and TOML's own bare ``09:00`` alike."""
    value = raw.get(key, default)
    if isinstance(value, time):
        return value
    if isinstance(value, str):
        try:
            return time.fromisoformat(value)
        except ValueError as exc:
            raise ConfigError(f'{path}: {key} must be a 24-hour clock time like "09:00"') from exc
    raise ConfigError(f'{path}: {key} must be a 24-hour clock time like "09:00"')


def _date(path: Path, value: Any, label: str) -> date_cls:
    if isinstance(value, datetime):
        raise ConfigError(f'{path}: {label} must be a date like "2026-12-24", not a datetime')
    if isinstance(value, date_cls):
        return value
    if isinstance(value, str):
        try:
            return date_cls.fromisoformat(value)
        except ValueError as exc:
            raise ConfigError(f'{path}: {label} must be a date like "2026-12-24"') from exc
    raise ConfigError(f'{path}: {label} must be a date like "2026-12-24"')


def _local_datetime(path: Path, value: Any, label: str, tz: ZoneInfo) -> datetime:
    """A wall-clock instant in the resource's timezone.

    An entry that already carries an offset is honoured as written; one that does not is
    interpreted in the resource's timezone, which is what the file says it means.
    """
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ConfigError(
                f'{path}: {label} must be a local datetime like "2026-12-31T12:00:00"'
            ) from exc
    if not isinstance(value, datetime):
        raise ConfigError(f'{path}: {label} must be a local datetime like "2026-12-31T12:00:00"')
    if value.tzinfo is None:
        return value.replace(tzinfo=tz)
    return value

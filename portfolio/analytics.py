import json
import logging
import re
import uuid
from datetime import timedelta
from datetime import timezone as dt_timezone
from urllib.parse import urlparse

from django.db import IntegrityError, transaction
from django.db.models import Case, CharField, Count, Q, Value, When
from django.db.models.functions import Cast, Concat
from django.middleware.csrf import get_token
from django.utils import timezone

from .models import FunnelEvent

logger = logging.getLogger(__name__)

VISITOR_COOKIE_NAME = "visitor_id"
FUNNEL_RETENTION_DAYS = 180
VISITOR_COOKIE_MAX_AGE = FUNNEL_RETENTION_DAYS * 86400

MAX_BEACON_BODY_BYTES = 2048
MAX_BEACON_METADATA_BYTES = 512

_UTM_SOURCE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_REFERRER_DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$")
_EMAIL_LIKE_RE = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
_LONG_DIGITS_RE = re.compile(r"\d{7,}")

ALLOWED_BEACON_METADATA_KEYS = frozenset({"lesson_option", "source"})
ALLOWED_LESSON_OPTIONS = frozenset({"trial", "regular_25", "regular_50"})
ALLOWED_CLICK_SOURCES = frozenset({"home_strip", "availability_preview"})


class BeaconValidationError(ValueError):
    """Raised when a client-submitted funnel beacon fails strict validation."""


def is_teacher_request(request) -> bool:
    """Return True when the request is authenticated as a Teacher."""
    user = getattr(request, "user", None)
    return bool(
        user is not None
        and getattr(user, "is_authenticated", False)
        and getattr(user, "role", None) == getattr(user.Role, "TEACHER", "teacher")
    )


def parse_visitor_id(raw_value: str | None) -> uuid.UUID | None:
    """Parse a valid UUID string, returning None for empty or malformed values."""
    if not raw_value or not isinstance(raw_value, str):
        return None
    cleaned = raw_value.strip()
    if not cleaned:
        return None
    try:
        return uuid.UUID(cleaned)
    except (ValueError, AttributeError, TypeError):
        return None


def get_visitor_id_from_request(request) -> uuid.UUID | None:
    """Read and validate the first-party visitor_id cookie from an HTTP request."""
    if request is None:
        return None
    return parse_visitor_id(request.COOKIES.get(VISITOR_COOKIE_NAME))


def resolve_or_mint_visitor_id(
    request,
) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    """Return `(visitor_uuid, minted_uuid)` for non-teacher requests."""
    if is_teacher_request(request):
        return None, None
    existing = get_visitor_id_from_request(request)
    if existing is not None:
        return existing, None
    minted = uuid.uuid4()
    return minted, minted


def set_visitor_cookie(request, response, visitor_uuid: uuid.UUID) -> None:
    """Set the anonymous first-party visitor_id cookie on an HTTP response."""
    response.set_cookie(
        VISITOR_COOKIE_NAME,
        str(visitor_uuid),
        max_age=VISITOR_COOKIE_MAX_AGE,
        httponly=True,
        samesite="Lax",
        secure=bool(request.is_secure()),
    )


def prepare_public_csrf_token(request) -> None:
    """Ensure Django issues a CSRF cookie for beacon POSTs on public pages."""
    if not is_teacher_request(request):
        get_token(request)


def ensure_visitor_cookie(request, response) -> uuid.UUID | None:
    """Issue a first-party visitor_id cookie if absent or invalid (skipping teachers)."""
    visitor_uuid, minted = resolve_or_mint_visitor_id(request)
    if minted is not None:
        set_visitor_cookie(request, response, minted)
    return visitor_uuid


def _contains_disallowed_pii_text(value: str) -> bool:
    if "@" in value or _EMAIL_LIKE_RE.search(value):
        return True
    if "://" in value or _LONG_DIGITS_RE.search(value):
        return True
    return False


def validate_utm_source(raw_value) -> str:
    """Validate and normalize an optional non-PII utm_source tag."""
    if raw_value is None:
        return ""
    if not isinstance(raw_value, str):
        raise BeaconValidationError("Invalid utm_source.")
    cleaned = raw_value.strip()
    if not cleaned:
        return ""
    if _contains_disallowed_pii_text(cleaned) or not _UTM_SOURCE_RE.match(cleaned):
        raise BeaconValidationError("Invalid utm_source.")
    return cleaned


def validate_referrer_domain(raw_value) -> str:
    """Validate and normalize an optional external referrer hostname (no paths/PII)."""
    if raw_value is None:
        return ""
    if not isinstance(raw_value, str):
        raise BeaconValidationError("Invalid referrer_domain.")
    cleaned = raw_value.strip().lower()
    if not cleaned:
        return ""
    if (
        len(cleaned) > 255
        or "@" in cleaned
        or "://" in cleaned
        or "/" in cleaned
        or "?" in cleaned
        or "#" in cleaned
        or not _REFERRER_DOMAIN_RE.match(cleaned)
    ):
        raise BeaconValidationError("Invalid referrer_domain.")
    return cleaned


def validate_beacon_metadata(raw_metadata, event_name: str) -> dict:
    """Strictly validate flat, non-PII beacon metadata against an allowlist."""
    if raw_metadata is None or raw_metadata == "":
        return {}
    if isinstance(raw_metadata, str):
        if len(raw_metadata.encode("utf-8")) > MAX_BEACON_METADATA_BYTES:
            raise BeaconValidationError("Metadata payload too large.")
        try:
            parsed = json.loads(raw_metadata)
        except ValueError as exc:
            raise BeaconValidationError("Invalid metadata JSON.") from exc
    elif isinstance(raw_metadata, dict):
        parsed = raw_metadata
    else:
        raise BeaconValidationError("Metadata must be a JSON object.")

    if not isinstance(parsed, dict):
        raise BeaconValidationError("Metadata must be a JSON object.")

    unknown_keys = set(parsed.keys()) - ALLOWED_BEACON_METADATA_KEYS
    if unknown_keys:
        raise BeaconValidationError("Unsupported metadata keys.")

    cleaned: dict[str, str] = {}
    for key, val in parsed.items():
        if not isinstance(val, str):
            raise BeaconValidationError("Invalid metadata value type.")
        val_clean = val.strip()
        if (
            not val_clean
            or len(val_clean) > 64
            or _contains_disallowed_pii_text(val_clean)
        ):
            raise BeaconValidationError("Invalid metadata value.")
        if key == "lesson_option" and val_clean not in ALLOWED_LESSON_OPTIONS:
            raise BeaconValidationError("Invalid lesson_option metadata.")
        if key == "source" and val_clean not in ALLOWED_CLICK_SOURCES:
            raise BeaconValidationError("Invalid source metadata.")
        cleaned[key] = val_clean

    if event_name != FunnelEvent.EventName.SLOT_CLICKED and cleaned:
        raise BeaconValidationError("Unexpected metadata for view event.")

    encoded = json.dumps(cleaned, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_BEACON_METADATA_BYTES:
        raise BeaconValidationError("Metadata payload too large.")
    return cleaned


def parse_beacon_payload(request) -> dict:
    """Parse and validate a CSRF-protected JSON or form-encoded beacon request."""
    raw_content_length = request.META.get("CONTENT_LENGTH")
    if raw_content_length:
        try:
            if int(raw_content_length) > MAX_BEACON_BODY_BYTES:
                raise BeaconValidationError("Payload too large.")
        except (TypeError, ValueError):
            pass

    content_type = (request.content_type or "").lower()
    if "application/json" in content_type:
        raw_body = request.body or b""
        if len(raw_body) > MAX_BEACON_BODY_BYTES:
            raise BeaconValidationError("Payload too large.")
        try:
            data = json.loads(raw_body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError) as exc:
            raise BeaconValidationError("Malformed JSON payload.") from exc
        if not isinstance(data, dict):
            raise BeaconValidationError("Payload must be a JSON object.")
        allowed_top_keys = {"event_name", "utm_source", "referrer_domain", "metadata"}
        if set(data.keys()) - allowed_top_keys:
            raise BeaconValidationError("Unsupported payload fields.")
    else:
        if getattr(request, "FILES", None):
            raise BeaconValidationError("File uploads are not allowed.")
        data = request.POST
        allowed_top_keys = {
            "csrfmiddlewaretoken",
            "event_name",
            "utm_source",
            "referrer_domain",
            "metadata",
        }
        if set(data.keys()) - allowed_top_keys:
            raise BeaconValidationError("Unsupported payload fields.")
        total_bytes = 0
        for key, values in data.lists():
            if len(values) > 1:
                raise BeaconValidationError("Duplicate payload fields are not allowed.")
            key_bytes = len(str(key).encode("utf-8"))
            for val in values:
                total_bytes += key_bytes + len(str(val).encode("utf-8"))
                if total_bytes > MAX_BEACON_BODY_BYTES:
                    raise BeaconValidationError("Payload too large.")

    event_name = (data.get("event_name") or "").strip()
    if event_name not in FunnelEvent.FRONTEND_EVENT_NAMES:
        raise BeaconValidationError("Invalid or disallowed event_name.")

    utm_source = validate_utm_source(data.get("utm_source"))
    referrer_domain = validate_referrer_domain(data.get("referrer_domain"))
    metadata = validate_beacon_metadata(data.get("metadata"), event_name)

    return {
        "event_name": event_name,
        "utm_source": utm_source,
        "referrer_domain": referrer_domain,
        "metadata": metadata,
    }


def record_funnel_event(
    *,
    tenant,
    event_name: str,
    visitor_id: uuid.UUID | None = None,
    user=None,
    utm_source: str = "",
    referrer_domain: str = "",
    metadata: dict | None = None,
) -> tuple[FunnelEvent | None, bool]:
    """
    Persist a FunnelEvent row inside an atomic savepoint, deduplicating daily view events.
    Returns `(event, created)` where `created` is False if deduplicated.
    """
    if tenant is None:
        return None, False

    ts = timezone.now()
    event_date = ts.astimezone(dt_timezone.utc).date()
    user_obj = (
        user
        if user is not None
        and getattr(user, "is_authenticated", True)
        and getattr(user, "pk", None)
        else None
    )

    is_daily_view = (
        event_name in FunnelEvent.VIEW_EVENT_NAMES and visitor_id is not None
    )
    try:
        with transaction.atomic():
            event = FunnelEvent.objects.create(
                tenant=tenant,
                event_name=event_name,
                visitor_id=visitor_id,
                user=user_obj,
                utm_source=utm_source or "",
                referrer_domain=referrer_domain or "",
                metadata=metadata or {},
                created_at=ts,
                event_date=event_date,
            )
            return event, True
    except IntegrityError:
        if is_daily_view:
            return None, False
        raise


def _get_default_tenant():
    from accounts.legal import get_default_tenant

    return get_default_tenant()


def _extract_request_attribution(request) -> tuple[str, str]:
    """Extract sanitized optional utm_source and external referrer_domain from an HTTP request."""
    if request is None:
        return "", ""

    utm_source = ""
    raw_utm = request.GET.get("utm_source") or request.POST.get("utm_source") or ""
    if raw_utm:
        try:
            utm_source = validate_utm_source(raw_utm)
        except BeaconValidationError:
            utm_source = ""

    referrer_domain = ""
    raw_referer = (request.META.get("HTTP_REFERER") or "").strip()
    if raw_referer:
        try:
            parsed = urlparse(raw_referer)
            host = (parsed.hostname or "").lower()
            request_host = (request.get_host() or "").split(":", 1)[0].lower()
            if host and host != request_host:
                referrer_domain = validate_referrer_domain(host)
        except (ValueError, BeaconValidationError):
            referrer_domain = ""

    return utm_source, referrer_domain


def resolve_visitor_id_for_user(
    *,
    tenant,
    user=None,
    visitor_id: uuid.UUID | None = None,
    request=None,
    prefer_signup_visitor: bool = True,
) -> uuid.UUID | None:
    """Resolve the visitor_id UUID, preferring the user's signup visitor_id when requested."""
    req_visitor = visitor_id or get_visitor_id_from_request(request)

    user_visitor = None
    if tenant is not None and user is not None and getattr(user, "pk", None):
        user_events = FunnelEvent.objects.filter(
            tenant=tenant,
            user=user,
            visitor_id__isnull=False,
        )
        user_visitor = (
            user_events.filter(event_name=FunnelEvent.EventName.SIGNUP_COMPLETED)
            .order_by("created_at", "id")
            .values_list("visitor_id", flat=True)
            .first()
        )
        if user_visitor is None:
            user_visitor = (
                user_events.order_by("created_at", "id")
                .values_list("visitor_id", flat=True)
                .first()
            )

    if prefer_signup_visitor and user_visitor is not None:
        return user_visitor
    if req_visitor is not None:
        return req_visitor
    return user_visitor


def resolve_attribution_for_visitor(
    *,
    tenant,
    visitor_id: uuid.UUID | None = None,
    user=None,
    request=None,
) -> tuple[str, str]:
    """Resolve non-PII utm_source and referrer_domain from request or prior FunnelEvents."""
    utm_source, referrer_domain = _extract_request_attribution(request)
    if (utm_source and referrer_domain) or tenant is None:
        return utm_source, referrer_domain

    prior_qs = FunnelEvent.objects.filter(tenant=tenant)
    if visitor_id is not None:
        prior_qs = prior_qs.filter(visitor_id=visitor_id)
    elif user is not None and getattr(user, "pk", None):
        prior_qs = prior_qs.filter(user=user)
    else:
        return utm_source, referrer_domain

    for prior_utm, prior_ref in prior_qs.order_by("created_at", "id").values_list(
        "utm_source", "referrer_domain"
    )[:10]:
        if not utm_source and prior_utm:
            utm_source = prior_utm
        if not referrer_domain and prior_ref:
            referrer_domain = prior_ref
        if utm_source and referrer_domain:
            break

    return utm_source, referrer_domain


def safe_record_backend_funnel_event(
    *,
    event_name: str,
    tenant=None,
    visitor_id: uuid.UUID | None = None,
    user=None,
    request=None,
    prefer_signup_visitor: bool = True,
    metadata: dict | None = None,
) -> FunnelEvent | None:
    """Safely record an authoritative backend FunnelEvent inside its own DB savepoint."""
    try:
        resolved_tenant = tenant or _get_default_tenant()
        if resolved_tenant is None:
            return None
        resolved_visitor = resolve_visitor_id_for_user(
            tenant=resolved_tenant,
            user=user,
            visitor_id=visitor_id,
            request=request,
            prefer_signup_visitor=prefer_signup_visitor,
        )
        utm_source, referrer_domain = resolve_attribution_for_visitor(
            tenant=resolved_tenant,
            visitor_id=resolved_visitor,
            user=user,
            request=request,
        )
        event, _ = record_funnel_event(
            tenant=resolved_tenant,
            event_name=event_name,
            visitor_id=resolved_visitor,
            user=user,
            utm_source=utm_source,
            referrer_domain=referrer_domain,
            metadata=metadata or {},
        )
        return event
    except Exception:
        logger.exception("Failed to record backend FunnelEvent '%s'", event_name)
        return None


def safe_record_trial_completed(*, booking, tenant=None) -> FunnelEvent | None:
    """Emit trial_completed idempotently when a TRIAL booking reaches COMPLETED."""
    try:
        from booking.models import Booking

        if (
            booking is None
            or getattr(booking, "lesson_type", None) != Booking.LessonType.TRIAL
            or getattr(booking, "status", None) != Booking.Status.COMPLETED
        ):
            return None

        resolved_tenant = tenant
        if resolved_tenant is None and getattr(booking, "teacher_id", None):
            from accounts.models import Tenant

            resolved_tenant = Tenant.objects.filter(
                teacher_profile_id=booking.teacher_id
            ).first()
        if resolved_tenant is None:
            return None

        if FunnelEvent.objects.filter(
            tenant=resolved_tenant,
            event_name=FunnelEvent.EventName.TRIAL_COMPLETED,
            metadata__booking_id=booking.id,
        ).exists():
            return None

        return safe_record_backend_funnel_event(
            tenant=resolved_tenant,
            event_name=FunnelEvent.EventName.TRIAL_COMPLETED,
            user=getattr(booking, "student", None),
            prefer_signup_visitor=True,
            metadata={
                "booking_id": booking.id,
                "duration_minutes": booking.duration_minutes,
            },
        )
    except Exception:
        logger.exception(
            "Failed to record trial_completed FunnelEvent for booking #%s",
            getattr(booking, "id", None),
        )
        return None


def handle_beacon_request(request) -> tuple[dict, int, uuid.UUID | None]:
    """Validate and record a frontend funnel beacon, returning `(payload, status, minted_uuid)`."""
    if is_teacher_request(request):
        return {"recorded": False, "ignored": True}, 200, None

    parsed = parse_beacon_payload(request)
    visitor_uuid, minted_visitor = resolve_or_mint_visitor_id(request)

    tenant = _get_default_tenant()
    if tenant is None:
        return {"recorded": False}, 200, minted_visitor

    user = (
        request.user
        if getattr(request, "user", None) and request.user.is_authenticated
        else None
    )
    _, created = record_funnel_event(
        tenant=tenant,
        event_name=parsed["event_name"],
        visitor_id=visitor_uuid,
        user=user,
        utm_source=parsed["utm_source"],
        referrer_domain=parsed["referrer_domain"],
        metadata=parsed["metadata"],
    )
    if created:
        return {"recorded": True}, 201, minted_visitor
    return {"recorded": False, "deduped": True}, 200, minted_visitor


FUNNEL_STEP_DEFINITIONS: tuple[tuple[str, str], ...] = (
    (FunnelEvent.EventName.LANDING_VIEW, "Landing Views"),
    (FunnelEvent.EventName.AVAILABILITY_PREVIEW_VIEW, "Availability Previews"),
    (FunnelEvent.EventName.SLOT_CLICKED, "Slot Clicks"),
    (FunnelEvent.EventName.SIGNUP_COMPLETED, "Sign Ups"),
    (FunnelEvent.EventName.EMAIL_VERIFIED, "Email Verified"),
    (FunnelEvent.EventName.BOOKING_REQUESTED, "Bookings Requested"),
    (FunnelEvent.EventName.TRIAL_COMPLETED, "Trials Completed"),
    (FunnelEvent.EventName.ORDER_INITIATED, "Orders Initiated"),
    (FunnelEvent.EventName.PAYMENT_COMPLETED, "Payments Completed"),
)


def format_conversion_rate(numerator: int, denominator: int) -> str:
    """Format a step-to-step percentage string or '—' when denominator is zero."""
    if denominator <= 0:
        return "—"
    pct = round((numerator / denominator) * 100, 1)
    return f"{pct:.1f}".rstrip("0").rstrip(".") + "%"


def build_conversion_funnel_summary(*, tenant, now=None) -> dict:
    """Aggregate 7d / 30d / All-Time distinct-visitor funnel metrics for a Tenant."""
    current_time = now or timezone.now()
    cutoff_7d = current_time - timedelta(days=7)
    cutoff_30d = current_time - timedelta(days=30)

    counts_by_window: dict[str, dict[str, int]] = {
        "7d": {},
        "30d": {},
        "all": {},
    }

    if tenant is not None:
        actor_expr = Case(
            When(
                visitor_id__isnull=False,
                then=Concat(Value("v:"), Cast("visitor_id", output_field=CharField())),
            ),
            When(
                user_id__isnull=False,
                then=Concat(Value("u:"), Cast("user_id", output_field=CharField())),
            ),
            default=Concat(Value("e:"), Cast("id", output_field=CharField())),
            output_field=CharField(),
        )
        rows = (
            FunnelEvent.objects.filter(tenant=tenant)
            .annotate(actor_key=actor_expr)
            .values("event_name")
            .annotate(
                count_7d=Count(
                    "actor_key",
                    filter=Q(created_at__gte=cutoff_7d),
                    distinct=True,
                ),
                count_30d=Count(
                    "actor_key",
                    filter=Q(created_at__gte=cutoff_30d),
                    distinct=True,
                ),
                count_all=Count("actor_key", distinct=True),
            )
        )
        for row in rows:
            ev_name = row["event_name"]
            counts_by_window["7d"][ev_name] = int(row["count_7d"] or 0)
            counts_by_window["30d"][ev_name] = int(row["count_30d"] or 0)
            counts_by_window["all"][ev_name] = int(row["count_all"] or 0)

    windows = []
    has_any_events = any(sum(win.values()) > 0 for win in counts_by_window.values())

    for win_key, win_label in (
        ("7d", "Last 7d"),
        ("30d", "Last 30d"),
        ("all", "All-Time"),
    ):
        win_counts = counts_by_window[win_key]
        raw_step_counts = [win_counts.get(key, 0) for key, _ in FUNNEL_STEP_DEFINITIONS]
        max_count = max(raw_step_counts) if raw_step_counts else 0

        steps = []
        prev_count = None
        for idx, (step_key, step_label) in enumerate(FUNNEL_STEP_DEFINITIONS):
            count = raw_step_counts[idx]
            if idx == 0:
                rate_display = "—"
            else:
                rate_display = format_conversion_rate(count, prev_count or 0)
            bar_pct = round((count / max_count) * 100) if max_count > 0 else 0
            steps.append(
                {
                    "key": step_key,
                    "label": step_label,
                    "count": count,
                    "rate_display": rate_display,
                    "bar_pct": bar_pct,
                }
            )
            prev_count = count

        landing_count = win_counts.get(FunnelEvent.EventName.LANDING_VIEW, 0)
        payment_count = win_counts.get(FunnelEvent.EventName.PAYMENT_COMPLETED, 0)
        guest_inquiries_count = win_counts.get(
            FunnelEvent.EventName.GUEST_INQUIRY_SENT, 0
        )
        windows.append(
            {
                "key": win_key,
                "label": win_label,
                "is_default": win_key == "7d",
                "steps": steps,
                "guest_inquiries_count": guest_inquiries_count,
                "overall_rate_display": format_conversion_rate(
                    payment_count, landing_count
                ),
            }
        )

    return {
        "has_events": has_any_events,
        "windows": windows,
    }

import logging
import time
from decimal import Decimal

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q
from django.db.models.functions import Greatest
from django.urls import reverse
from django.utils import timezone

from .models import Conversation, GuestInquiry, Message
from .presence import is_user_in_room
from .utils import linkify_message_text

logger = logging.getLogger(__name__)

DEBOUNCE_FLAG_KEY = "chat_digest_pending:{recipient_id}:{conversation_id}"
DEBOUNCE_FLAG_TIMEOUT = 900  # 15 minutes


def clear_digest_debounce_flag(recipient_id: int, conversation_id) -> None:
    """
    Clears the atomic digest debounce cache flag for a recipient in a conversation.
    """
    try:
        cache.delete(
            DEBOUNCE_FLAG_KEY.format(
                recipient_id=recipient_id, conversation_id=conversation_id
            )
        )
    except Exception as exc:
        logger.warning(
            "Failed to clear digest debounce flag for recipient %s in conversation %s: %s",
            recipient_id,
            conversation_id,
            exc,
        )


def schedule_unread_message_digest(conversation_id, recipient_id: int) -> bool:
    """
    Schedules an offline email digest task if the recipient is not currently in the room
    and does not already have a pending digest task scheduled.
    Sets an atomic Redis cache flag: chat_digest_pending:{recipient_id}:{conversation_id}
    with a 15-minute TTL (timeout=900) and enqueues send_unread_message_digest.apply_async(countdown=900).
    """
    if is_user_in_room(conversation_id, recipient_id):
        logger.debug(
            "Recipient #%s has active room presence in conversation %s; skipping digest schedule.",
            recipient_id,
            conversation_id,
        )
        return False

    key = DEBOUNCE_FLAG_KEY.format(
        recipient_id=recipient_id, conversation_id=conversation_id
    )
    is_set = cache.add(key, True, timeout=DEBOUNCE_FLAG_TIMEOUT)
    if not is_set:
        logger.debug(
            "Debounce flag already active for recipient #%s in conversation %s; skipping duplicate schedule.",
            recipient_id,
            conversation_id,
        )
        return False

    try:
        from .tasks import send_unread_message_digest

        send_unread_message_digest.apply_async(
            args=[str(conversation_id), recipient_id],
            countdown=900,
        )
        return True
    except Exception as exc:
        clear_digest_debounce_flag(recipient_id, conversation_id)
        logger.warning(
            "Failed to enqueue send_unread_message_digest for conversation %s, recipient #%s: %s",
            conversation_id,
            recipient_id,
            exc,
        )
        return False


def broadcast_chat_message(message: Message) -> None:
    channel_layer = get_channel_layer()
    if channel_layer is None:
        return

    group_name = Conversation.get_group_name(message.conversation_id)
    payload = {
        "type": "chat_message",
        "message": {
            "id": message.id,
            "conversation_id": str(message.conversation_id),
            "sender_id": message.sender_id,
            "sender_username": message.sender.username,
            "text": message.text,
            "rendered_text": linkify_message_text(message.text),
            "message_type": message.message_type,
            "metadata": message.metadata,
            "created_at": message.created_at.isoformat(),
        },
    }
    try:
        async_to_sync(channel_layer.group_send)(group_name, payload)
    except Exception as exc:
        logger.warning(
            "Failed to broadcast chat message %s to group %s: %s",
            message.id,
            group_name,
            exc,
        )


def get_total_unread_chat_count(user) -> int:
    """
    Returns the total number of unread incoming chat messages across all
    active conversations for the given user.
    """
    if not user:
        return 0
    if hasattr(user, "is_authenticated") and not user.is_authenticated:
        return 0
    user_id = getattr(user, "id", user)
    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        return 0

    return (
        Message.objects.filter(
            (
                Q(conversation__student_id=user_id)
                & Q(id__gt=F("conversation__student_last_read_message_id"))
            )
            | (
                Q(conversation__teacher_id=user_id)
                & Q(id__gt=F("conversation__teacher_last_read_message_id"))
            )
        )
        .exclude(sender_id=user_id)
        .count()
    )


def broadcast_unread_chat_count(
    user,
    conversation_id=None,
    snippet: str | None = None,
    sender=None,
    timestamp: str | None = None,
    conversation_unread_count: int | None = None,
) -> None:
    """
    Broadcasts the recipient's Unread Message Count (and optional conversation metadata
    on new message commits) to the user's notification channel (user_<user_id>)
    so that topbar navigation badges and the Conversation Inbox update in real time.
    """
    channel_layer = get_channel_layer()
    if channel_layer is None:
        return

    user_id = getattr(user, "id", user)
    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        return

    unread_count = get_total_unread_chat_count(user_id)
    group_name = f"user_{user_id}"
    payload = {
        "type": "unread_chat_count",
        "count": unread_count,
        "unread_count": unread_count,
    }

    if conversation_id is not None:
        payload["conversation_id"] = str(conversation_id)
        try:
            payload["conversation_url"] = reverse(
                "chat:conversation_detail",
                kwargs={"conversation_id": conversation_id},
            )
        except Exception:
            payload["conversation_url"] = f"/messages/{conversation_id}/"

    if conversation_unread_count is not None:
        payload["conversation_unread_count"] = conversation_unread_count

    if snippet is not None:
        payload["snippet"] = snippet

    if sender is not None:
        sender_name = sender.get_full_name() or getattr(sender, "username", "")
        payload["sender_name"] = sender_name
        payload["sender_initial"] = sender_name[0].upper() if sender_name else "?"

        profile = getattr(sender, "teacher_profile", None) or getattr(
            sender, "student_profile", None
        )
        avatar_url = ""
        if profile and getattr(profile, "profile_picture", None):
            try:
                avatar_url = profile.profile_picture.url
            except (ValueError, AttributeError):
                avatar_url = ""
        payload["sender_avatar_url"] = avatar_url

        try:
            from accounts.avatar_utils import get_avatar_color

            payload["sender_color"] = get_avatar_color(sender.id)
        except Exception:
            payload["sender_color"] = "#1e3a8a"

    if timestamp is not None:
        payload["timestamp"] = timestamp

    try:
        async_to_sync(channel_layer.group_send)(group_name, payload)
    except Exception as exc:
        logger.warning(
            "Failed to broadcast unread_chat_count to group %s: %s",
            group_name,
            exc,
        )


def get_or_create_conversation(student, teacher) -> tuple[Conversation, bool]:
    if getattr(student, "role", None) != "student":
        raise ValidationError({"student": "Student must have the student role."})
    if getattr(teacher, "role", None) != "teacher":
        raise ValidationError({"teacher": "Teacher must have the teacher role."})
    if student.id == teacher.id:
        raise ValidationError({"teacher": "Self-conversations are not permitted."})

    with transaction.atomic():
        conversation, created = Conversation.objects.get_or_create(
            student=student,
            teacher=teacher,
        )
    return conversation, created


def advance_watermark(conversation: Conversation, user, message_id: int) -> int:
    if not message_id or message_id <= 0:
        return 0

    if user.id == conversation.student_id:
        field = "student_last_read_message_id"
    elif user.id == conversation.teacher_id:
        field = "teacher_last_read_message_id"
    else:
        raise ValueError("User is not a participant of this conversation.")

    clear_digest_debounce_flag(user.id, conversation.id)

    old_val = (
        Conversation.objects.filter(id=conversation.id)
        .values_list(field, flat=True)
        .first()
        or 0
    )
    if message_id > old_val:
        Conversation.objects.filter(id=conversation.id).update(
            **{field: Greatest(F(field), message_id)}
        )
        updated_val = (
            Conversation.objects.filter(id=conversation.id)
            .values_list(field, flat=True)
            .first()
            or 0
        )
        if updated_val > old_val:
            transaction.on_commit(lambda: broadcast_unread_chat_count(user))
        return updated_val

    return old_val


def send_message(
    conversation: Conversation,
    sender,
    text: str,
    message_type: str = Message.MessageType.TEXT,
    metadata: dict | None = None,
    snippet: str | None = None,
) -> Message:
    if metadata is None:
        metadata = {}

    stripped_text = text.strip() if text else ""
    if message_type == Message.MessageType.TEXT and not stripped_text:
        raise ValidationError(
            {"text": "Message text cannot be empty or whitespace only."}
        )

    if snippet is not None:
        resolved_snippet = snippet[:120]
    elif len(stripped_text) > 120:
        resolved_snippet = stripped_text[:117] + "..."
    else:
        resolved_snippet = stripped_text

    with transaction.atomic():
        message = Message(
            conversation=conversation,
            sender=sender,
            message_type=message_type,
            text=stripped_text,
            metadata=metadata,
        )
        message.full_clean()
        message.save()

        now = message.created_at or timezone.now()

        if sender.id == conversation.student_id:
            Conversation.objects.filter(id=conversation.id).update(
                last_message_at=now,
                last_message_snippet=resolved_snippet,
                student_last_read_message_id=Greatest(
                    F("student_last_read_message_id"),
                    message.id,
                ),
            )
        elif sender.id == conversation.teacher_id:
            Conversation.objects.filter(id=conversation.id).update(
                last_message_at=now,
                last_message_snippet=resolved_snippet,
                teacher_last_read_message_id=Greatest(
                    F("teacher_last_read_message_id"),
                    message.id,
                ),
            )

        recipient = conversation.get_counterpart(sender)
        conv_id = conversation.id
        recipient_id = recipient.id
        iso_timestamp = now.isoformat()
        conv_unread_count = conversation.get_unread_count(recipient)
        transaction.on_commit(lambda: broadcast_chat_message(message))
        transaction.on_commit(
            lambda: broadcast_unread_chat_count(
                recipient,
                conversation_id=conv_id,
                snippet=resolved_snippet,
                sender=sender,
                timestamp=iso_timestamp,
                conversation_unread_count=conv_unread_count,
            )
        )
        if message_type == Message.MessageType.TEXT:
            transaction.on_commit(
                lambda: schedule_unread_message_digest(conv_id, recipient_id)
            )

    return message


def record_booking_event(booking, event_type: str) -> Message | None:
    """
    Records a structured system event in the conversation between the booking's
    student and teacher.

    Supported event types:
      - 'booking_requested': student submitted a lesson booking request
      - 'booking_confirmed': teacher accepted/confirmed the lesson
      - 'cancellation_requested': student requested lesson cancellation
      - 'booking_cancelled': lesson was cancelled (by teacher or cancellation accepted)

    Returns the created Message instance, or None if recording failed.
    """
    valid_events = {
        "booking_requested",
        "booking_confirmed",
        "cancellation_requested",
        "booking_cancelled",
    }
    if event_type not in valid_events:
        logger.warning(
            "Unknown booking event_type '%s' passed to record_booking_event.",
            event_type,
        )
        return None

    if not booking or not getattr(booking, "id", None):
        logger.warning("Invalid booking instance passed to record_booking_event.")
        return None

    try:
        student = booking.student
        teacher_user = booking.teacher.user

        conversation, _ = get_or_create_conversation(
            student=student, teacher=teacher_user
        )

        if event_type in ("booking_requested", "cancellation_requested"):
            sender = student
            action_url = reverse("booking:teacher_dashboard")
        else:
            sender = teacher_user
            action_url = ""

        formatted_date = booking.start_at.strftime("%b %d")

        if event_type == "booking_requested":
            snippet = f"📅 Lesson Request submitted for {formatted_date}"
        elif event_type == "booking_confirmed":
            snippet = f"✅ Lesson Confirmed for {formatted_date}"
        elif event_type == "cancellation_requested":
            snippet = f"⚠️ Cancellation Requested for {formatted_date}"
        elif event_type == "booking_cancelled":
            snippet = f"❌ Lesson Cancelled for {formatted_date}"
        else:
            snippet = f"📅 Booking update for {formatted_date}"

        metadata = {
            "event_type": event_type,
            "booking_id": booking.id,
            "student_name": student.get_full_name() or student.username,
            "lesson_type": booking.lesson_type,
            "lesson_type_display": booking.get_lesson_type_display(),
            "duration_minutes": booking.duration_minutes,
            "start_at": booking.start_at.isoformat(),
            "end_at": booking.end_at.isoformat(),
            "status": booking.status,
            "status_display": booking.get_status_display(),
            "action_url": action_url,
        }
        if booking.student_package_id and booking.student_package is not None:
            held_amt = booking.held_amount or booking.price or Decimal("0.00")
            metadata.update(
                {
                    "funding_source": "package",
                    "student_package_id": booking.student_package_id,
                    "package_title": booking.student_package.title,
                    "held_amount": f"{held_amt:.2f}",
                    "funding_label": (
                        f"Package Credit · {booking.student_package.title} "
                        f"(${held_amt:.2f} value)"
                    ),
                }
            )
        elif booking.price and booking.price > Decimal("0.00"):
            metadata["funding_source"] = "wallet"
        else:
            metadata["funding_source"] = "free"

        return send_message(
            conversation=conversation,
            sender=sender,
            text="",
            message_type=Message.MessageType.SYSTEM_EVENT,
            metadata=metadata,
            snippet=snippet,
        )
    except Exception as exc:
        logger.exception(
            "Failed to record booking event '%s' for booking #%s: %s",
            event_type,
            getattr(booking, "id", None),
            exc,
        )
        return None


GUEST_INQUIRY_TIMING_SALT = "portfolio.guest_inquiry.timing"
DEFAULT_GUEST_INQUIRY_MIN_FILL_SECONDS = 3
DEFAULT_GUEST_INQUIRY_MAX_TOKEN_AGE_SECONDS = 86400


def build_guest_inquiry_timing_token(issued_at: float | None = None) -> str:
    """Create a signed timestamp token used to enforce minimum Quick Contact form fill time."""
    ts = float(time.time() if issued_at is None else issued_at)
    return signing.dumps({"ts": ts}, salt=GUEST_INQUIRY_TIMING_SALT)


def verify_guest_inquiry_timing_token(
    token: str | None,
    *,
    min_seconds: float | None = None,
    max_age_seconds: int = DEFAULT_GUEST_INQUIRY_MAX_TOKEN_AGE_SECONDS,
) -> tuple[bool, str]:
    """Validate a signed Quick Contact timing token and enforce minimum fill duration."""
    if not token or not isinstance(token, str):
        return False, "missing"

    try:
        payload = signing.loads(
            token,
            salt=GUEST_INQUIRY_TIMING_SALT,
            max_age=max_age_seconds,
        )
    except signing.SignatureExpired:
        return False, "expired"
    except signing.BadSignature:
        return False, "invalid"

    if not isinstance(payload, dict) or "ts" not in payload:
        return False, "invalid"

    try:
        issued_ts = float(payload["ts"])
    except (TypeError, ValueError):
        return False, "invalid"

    resolved_min = (
        float(min_seconds)
        if min_seconds is not None
        else float(
            getattr(
                settings,
                "GUEST_INQUIRY_MIN_FILL_SECONDS",
                DEFAULT_GUEST_INQUIRY_MIN_FILL_SECONDS,
            )
        )
    )
    elapsed = time.time() - issued_ts
    if elapsed < 0 or elapsed < resolved_min:
        return False, "too_fast"
    return True, "ok"


def get_unresolved_guest_inquiry_count(teacher_user) -> int:
    """Return open GuestInquiry count scoped strictly to the given teacher's Tenant."""
    if not teacher_user or not getattr(teacher_user, "is_authenticated", False):
        return 0
    return GuestInquiry.objects.filter(
        tenant__teacher_profile__user=teacher_user,
        is_resolved=False,
    ).count()


def _notify_teacher_guest_inquiry(inquiry: GuestInquiry) -> None:
    """Emit an in-app Bell notification for the teacher when a new GuestInquiry is created."""
    from notifications.models import Notification
    from notifications.services import create_and_send_notification

    teacher_profile = getattr(inquiry.tenant, "teacher_profile", None)
    teacher_user = getattr(teacher_profile, "user", None)
    if teacher_user is None:
        return

    try:
        if inquiry.topic == GuestInquiry.Topic.ALTERNATIVE_PAYMENT:
            title = f"New payment inquiry from {inquiry.name}"
        else:
            title = f"New guest inquiry from {inquiry.name}"

        normalized_body = " ".join((inquiry.message or "").split())
        if len(normalized_body) > 120:
            preview = normalized_body[:117].rstrip() + "..."
        else:
            preview = normalized_body
        message_text = preview or f"Reply via {inquiry.contact}"

        create_and_send_notification(
            recipient=teacher_user,
            actor=None,
            event_type=Notification.EventType.GUEST_INQUIRY_RECEIVED,
            level=Notification.Level.INFO,
            title=title,
            message=message_text,
            action_url=f"{reverse('chat:guest_inquiries')}?status=open",
            metadata={
                "guest_inquiry_id": inquiry.id,
                "topic": inquiry.topic,
                "sender_name": inquiry.name,
            },
        )
    except Exception:
        logger.exception(
            "Failed to emit in-app notification for GuestInquiry #%s", inquiry.id
        )


def create_guest_inquiry(
    *,
    tenant,
    name: str,
    contact: str,
    topic: str,
    message: str,
    on_saved=None,
) -> GuestInquiry:
    """Persist a validated GuestInquiry, emit Bell notification, and schedule email on commit."""
    from .tasks import safe_enqueue_guest_inquiry_email

    with transaction.atomic():
        inquiry = GuestInquiry.objects.create(
            tenant=tenant,
            name=name,
            contact=contact,
            topic=topic,
            message=message,
        )
        _notify_teacher_guest_inquiry(inquiry)
        if callable(on_saved):
            on_saved(inquiry)
        transaction.on_commit(lambda: safe_enqueue_guest_inquiry_email(inquiry.id))
    return inquiry


def set_guest_inquiry_resolved(
    inquiry: GuestInquiry,
    *,
    actor,
    is_resolved: bool,
) -> GuestInquiry:
    """Update resolution status, audit fields, and sync Bell read state for a GuestInquiry."""
    from notifications.models import Notification
    from notifications.services import mark_guest_inquiry_notifications_as_read

    inquiry.is_resolved = is_resolved
    if is_resolved:
        inquiry.resolved_at = timezone.now()
        inquiry.resolved_by = actor
    else:
        inquiry.resolved_at = None
        inquiry.resolved_by = None
    inquiry.save(update_fields=["is_resolved", "resolved_at", "resolved_by"])
    if is_resolved:
        teacher_profile = getattr(inquiry.tenant, "teacher_profile", None)
        teacher_user = getattr(teacher_profile, "user", None) or actor
        if teacher_user is not None:
            mark_guest_inquiry_notifications_as_read(
                teacher_user,
                inquiry.id,
                event_types=[Notification.EventType.GUEST_INQUIRY_RECEIVED],
            )
    return inquiry

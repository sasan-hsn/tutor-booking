import logging
from decimal import Decimal

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q
from django.db.models.functions import Greatest
from django.urls import reverse
from django.utils import timezone

from .models import Conversation, Message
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

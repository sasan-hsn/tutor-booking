import logging
from zoneinfo import ZoneInfo

from django.urls import reverse
from django.utils import timezone

from notifications.models import Notification
from notifications.services import (
    create_and_send_notification,
    mark_booking_notifications_as_read,
)

logger = logging.getLogger(__name__)


def _format_booking_when(booking, recipient) -> str:
    """Format booking.start_at in the recipient's profile timezone (e.g. 'Thu, Dec 10 at 11:00 AM')."""
    tz_name = getattr(recipient, "timezone", None) or "UTC"
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo("UTC")
    local_start = timezone.localtime(booking.start_at, tz)
    hour_12 = local_start.strftime("%I").lstrip("0") or "12"
    return (
        f"{local_start.strftime('%a, %b')} {local_start.day} at "
        f"{hour_12}:{local_start.strftime('%M')} {local_start.strftime('%p')}"
    )


def _build_booking_metadata(booking, participant_name: str) -> dict:
    """Build standardized contextual metadata dictionary for booking notifications."""
    return {
        "booking_id": booking.id,
        "lesson_duration": booking.duration_minutes,
        "start_time": booking.start_at.isoformat(),
        "participant_name": participant_name,
        "lesson_type": booking.lesson_type,
    }


def notify_booking_requested(booking):
    """Notify the teacher when a student submits a new booking request."""
    try:
        teacher_user = booking.teacher.user
        action_url = reverse("booking:teacher_dashboard")
        metadata = _build_booking_metadata(booking, booking.student_display_name)
        lesson_type = booking.get_lesson_type_display()
        when = _format_booking_when(booking, teacher_user)
        return create_and_send_notification(
            recipient=teacher_user,
            actor=booking.student,
            event_type=Notification.EventType.BOOKING_REQUESTED,
            level=Notification.Level.INFO,
            title="New Lesson Request",
            message=f"{booking.student_display_name} requested a {booking.duration_minutes}-minute {lesson_type} for {when}.",
            action_url=action_url,
            metadata=metadata,
        )
    except Exception:
        logger.exception(
            "Failed to emit booking_requested notification for booking #%s", booking.id
        )
        return None


def notify_booking_confirmed(booking):
    """Notify the student when the teacher confirms their booking request."""
    try:
        action_url = reverse("booking:student_dashboard")
        metadata = _build_booking_metadata(booking, booking.teacher_display_name)
        lesson_type = booking.get_lesson_type_display()
        when = _format_booking_when(booking, booking.student)
        return create_and_send_notification(
            recipient=booking.student,
            actor=booking.teacher.user,
            event_type=Notification.EventType.BOOKING_CONFIRMED,
            level=Notification.Level.SUCCESS,
            title="Lesson Confirmed",
            message=f"Your {lesson_type} with {booking.teacher_display_name} on {when} has been confirmed.",
            action_url=action_url,
            metadata=metadata,
        )
    except Exception:
        logger.exception(
            "Failed to emit booking_confirmed notification for booking #%s", booking.id
        )
        return None


def notify_booking_declined(booking):
    """Notify the student when the teacher declines their booking request."""
    try:
        action_url = reverse("booking:student_dashboard")
        metadata = _build_booking_metadata(booking, booking.teacher_display_name)
        lesson_type = booking.get_lesson_type_display()
        when = _format_booking_when(booking, booking.student)
        return create_and_send_notification(
            recipient=booking.student,
            actor=booking.teacher.user,
            event_type=Notification.EventType.BOOKING_DECLINED,
            level=Notification.Level.WARNING,
            title="Lesson Request Declined",
            message=f"{booking.teacher_display_name} was unable to accept your {lesson_type} request for {when}.",
            action_url=action_url,
            metadata=metadata,
        )
    except Exception:
        logger.exception(
            "Failed to emit booking_declined notification for booking #%s", booking.id
        )
        return None


def notify_cancellation_requested(booking):
    """Notify the teacher when a student requests cancellation of a lesson."""
    try:
        teacher_user = booking.teacher.user
        action_url = reverse("booking:teacher_dashboard")
        metadata = _build_booking_metadata(booking, booking.student_display_name)
        lesson_type = booking.get_lesson_type_display()
        when = _format_booking_when(booking, teacher_user)
        return create_and_send_notification(
            recipient=teacher_user,
            actor=booking.student,
            event_type=Notification.EventType.CANCELLATION_REQUESTED,
            level=Notification.Level.WARNING,
            title="Cancellation Requested",
            message=f"{booking.student_display_name} requested to cancel their {lesson_type} on {when}.",
            action_url=action_url,
            metadata=metadata,
        )
    except Exception:
        logger.exception(
            "Failed to emit cancellation_requested notification for booking #%s",
            booking.id,
        )
        return None


def notify_booking_cancelled(booking, cancelled_by=None):
    """Notify the student when their booking is cancelled by the teacher."""
    mark_booking_reminders_read(booking)
    try:
        action_url = reverse("booking:student_dashboard")
        metadata = _build_booking_metadata(booking, booking.teacher_display_name)
        actor = cancelled_by if cancelled_by is not None else booking.teacher.user
        lesson_type = booking.get_lesson_type_display()
        when = _format_booking_when(booking, booking.student)
        return create_and_send_notification(
            recipient=booking.student,
            actor=actor,
            event_type=Notification.EventType.BOOKING_CANCELLED,
            level=Notification.Level.WARNING,
            title="Lesson Cancelled",
            message=f"Your {lesson_type} with {booking.teacher_display_name} on {when} has been cancelled.",
            action_url=action_url,
            metadata=metadata,
        )
    except Exception:
        logger.exception(
            "Failed to emit booking_cancelled notification for booking #%s", booking.id
        )
        return None


def notify_booking_expired(booking):
    """Notify both student and teacher when a pending booking expires."""
    notifications = []
    lesson_type = booking.get_lesson_type_display()
    # 1. Notify student
    try:
        action_url_student = reverse("booking:student_dashboard")
        student_metadata = _build_booking_metadata(
            booking, booking.teacher_display_name
        )
        student_when = _format_booking_when(booking, booking.student)
        notif_student = create_and_send_notification(
            recipient=booking.student,
            actor=None,
            event_type=Notification.EventType.BOOKING_EXPIRED,
            level=Notification.Level.WARNING,
            title="Lesson Request Expired",
            message=f"Your {lesson_type} request with {booking.teacher_display_name} for {student_when} has expired.",
            action_url=action_url_student,
            metadata=student_metadata,
        )
        notifications.append(notif_student)
    except Exception:
        logger.exception(
            "Failed to emit booking_expired notification to student for booking #%s",
            booking.id,
        )

    # 2. Notify teacher
    try:
        teacher_user = booking.teacher.user
        action_url_teacher = reverse("booking:teacher_dashboard")
        teacher_metadata = _build_booking_metadata(
            booking, booking.student_display_name
        )
        teacher_when = _format_booking_when(booking, teacher_user)
        notif_teacher = create_and_send_notification(
            recipient=teacher_user,
            actor=None,
            event_type=Notification.EventType.BOOKING_EXPIRED,
            level=Notification.Level.WARNING,
            title="Lesson Request Expired",
            message=f"The {lesson_type} request from {booking.student_display_name} for {teacher_when} has expired.",
            action_url=action_url_teacher,
            metadata=teacher_metadata,
        )
        notifications.append(notif_teacher)
    except Exception:
        logger.exception(
            "Failed to emit booking_expired notification to teacher for booking #%s",
            booking.id,
        )

    # 3. Auto-mark teacher's stale booking_requested notification as read
    mark_booking_notifications_as_read(
        recipient=booking.teacher.user,
        booking_id=booking.id,
        event_types=[Notification.EventType.BOOKING_REQUESTED],
    )

    return notifications


def mark_booking_requests_read(booking):
    """
    Mark actionable teacher notifications for this booking (booking_requested,
    cancellation_requested) as read.
    """
    return mark_booking_notifications_as_read(
        recipient=booking.teacher.user,
        booking_id=booking.id,
        event_types=[
            Notification.EventType.BOOKING_REQUESTED,
            Notification.EventType.CANCELLATION_REQUESTED,
        ],
    )


def notify_lesson_reminder_24h_student(booking):
    """Notify the student 24 hours before their scheduled lesson."""
    try:
        action_url = f"{reverse('booking:student_dashboard')}#booking-{booking.id}"
        metadata = _build_booking_metadata(booking, booking.teacher_display_name)
        lesson_type = booking.get_lesson_type_display()
        when = _format_booking_when(booking, booking.student)
        return create_and_send_notification(
            recipient=booking.student,
            actor=None,
            event_type=Notification.EventType.LESSON_REMINDER_24H,
            level=Notification.Level.INFO,
            title="Upcoming Lesson Reminder",
            message=f"Your {booking.duration_minutes}-minute {lesson_type} with {booking.teacher_display_name} is scheduled for tomorrow ({when}).",
            action_url=action_url,
            metadata=metadata,
        )
    except Exception:
        logger.exception(
            "Failed to emit lesson_reminder_24h notification for booking #%s",
            booking.id,
        )
        return None


def notify_lesson_reminder_1h_student(booking):
    """Notify the student 1 hour before their scheduled lesson."""
    try:
        action_url = f"{reverse('booking:student_dashboard')}#booking-{booking.id}"
        metadata = _build_booking_metadata(booking, booking.teacher_display_name)
        lesson_type = booking.get_lesson_type_display()
        return create_and_send_notification(
            recipient=booking.student,
            actor=None,
            event_type=Notification.EventType.LESSON_REMINDER_1H,
            level=Notification.Level.WARNING,
            title="Lesson Starting Soon",
            message=f"Your {booking.duration_minutes}-minute {lesson_type} with {booking.teacher_display_name} starts in 1 hour.",
            action_url=action_url,
            metadata=metadata,
        )
    except Exception:
        logger.exception(
            "Failed to emit lesson_reminder_1h student notification for booking #%s",
            booking.id,
        )
        return None


def notify_lesson_reminder_1h_teacher(booking):
    """Notify the teacher 1 hour before their scheduled lesson."""
    try:
        action_url = f"{reverse('booking:teacher_dashboard')}#booking-{booking.id}"
        metadata = _build_booking_metadata(booking, booking.student_display_name)
        lesson_type = booking.get_lesson_type_display()
        return create_and_send_notification(
            recipient=booking.teacher.user,
            actor=None,
            event_type=Notification.EventType.LESSON_REMINDER_1H,
            level=Notification.Level.WARNING,
            title="Lesson Starting Soon",
            message=f"Your {booking.duration_minutes}-minute {lesson_type} with {booking.student_display_name} starts in 1 hour.",
            action_url=action_url,
            metadata=metadata,
        )
    except Exception:
        logger.exception(
            "Failed to emit lesson_reminder_1h teacher notification for booking #%s",
            booking.id,
        )
        return None


def mark_booking_reminders_read(booking):
    """
    Mark unread reminder notifications (24h, 1h) for both student and teacher
    associated with this booking as read.
    """
    event_types = [
        Notification.EventType.LESSON_REMINDER_24H,
        Notification.EventType.LESSON_REMINDER_1H,
    ]
    try:
        if booking.student:
            mark_booking_notifications_as_read(
                recipient=booking.student,
                booking_id=booking.id,
                event_types=event_types,
            )
        if hasattr(booking, "teacher") and booking.teacher and booking.teacher.user:
            mark_booking_notifications_as_read(
                recipient=booking.teacher.user,
                booking_id=booking.id,
                event_types=event_types,
            )
    except Exception:
        logger.exception(
            "Failed to mark reminder notifications as read for booking #%s", booking.id
        )


def notify_dispute_opened(booking):
    """Create and send an in-platform DISPUTE_OPENED notification to the teacher."""
    try:
        metadata = _build_booking_metadata(booking, booking.student_display_name)
        metadata["held_amount"] = f"{booking.held_amount:.2f}"
        return create_and_send_notification(
            recipient=booking.teacher.user,
            actor=booking.student,
            event_type=Notification.EventType.DISPUTE_OPENED,
            level=Notification.Level.WARNING,
            title="New Lesson Dispute Opened",
            message=(
                f"{booking.student_display_name} opened a dispute for "
                f"Booking #{booking.id} (${booking.held_amount:.2f})."
            ),
            action_url=reverse("payments:teacher_finance"),
            metadata=metadata,
        )
    except Exception:
        logger.exception(
            "Failed to emit dispute_opened notification for booking #%s",
            booking.id,
        )
        return None


_DISPUTE_OUTCOME_LABELS: dict[str, str] = {
    "EXPIRED_AUTO_STUDENT": "as auto-expired in student favor (funds released)",
    "STUDENT_FAVOR": "in student favor (funds released)",
    "TEACHER_FAVOR": "in teacher favor (lesson completed)",
}


def notify_dispute_resolved(booking, *, resolution: str):
    """Create and send deduplicated in-platform DISPUTE_RESOLVED notifications to both parties."""
    from .models import Booking

    created = []
    is_student_release = resolution in (
        Booking.DisputeResolution.STUDENT_FAVOR,
        Booking.DisputeResolution.EXPIRED_AUTO_STUDENT,
    )
    outcome_label = _DISPUTE_OUTCOME_LABELS.get(
        resolution, "in teacher favor (lesson completed)"
    )

    targets = [
        (
            "student",
            booking.student,
            booking.teacher_display_name,
            (
                Notification.Level.SUCCESS
                if is_student_release
                else Notification.Level.INFO
            ),
            (
                f"Your dispute for Booking #{booking.id} with "
                f"{booking.teacher_display_name} was resolved {outcome_label}."
            ),
            f"{reverse('booking:student_dashboard')}#booking-{booking.id}",
        ),
        (
            "teacher",
            booking.teacher.user,
            booking.student_display_name,
            Notification.Level.INFO,
            (
                f"Dispute for Booking #{booking.id} with "
                f"{booking.student_display_name} was resolved {outcome_label}."
            ),
            reverse("payments:teacher_finance"),
        ),
    ]

    for role, recipient, counterpart_name, level, message, action_url in targets:
        try:
            if Notification.objects.filter(
                recipient=recipient,
                event_type=Notification.EventType.DISPUTE_RESOLVED,
                metadata__booking_id=booking.id,
            ).exists():
                continue
            metadata = _build_booking_metadata(booking, counterpart_name)
            metadata["dispute_resolution"] = resolution
            created.append(
                create_and_send_notification(
                    recipient=recipient,
                    actor=booking.teacher.user,
                    event_type=Notification.EventType.DISPUTE_RESOLVED,
                    level=level,
                    title="Lesson Dispute Resolved",
                    message=message,
                    action_url=action_url,
                    metadata=metadata,
                )
            )
        except Exception:
            logger.exception(
                "Failed to emit dispute_resolved notification to %s for booking #%s",
                role,
                booking.id,
            )

    return created

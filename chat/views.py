import json
import logging
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import F, Q
from django.http import Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.avatar_utils import get_avatar_color
from accounts.decorators import teacher_required
from accounts.rate_limiting import get_client_ip
from booking.models import Booking
from portfolio.models import TeacherProfile

from .models import Conversation, GuestInquiry, Message
from .services import (
    advance_watermark,
    clear_digest_debounce_flag,
    get_or_create_conversation,
    get_total_unread_chat_count,
    get_unresolved_guest_inquiry_count,
    send_message,
    set_guest_inquiry_resolved,
)
from .utils import (
    check_chat_rate_limit,
    format_compact_relative_time,
    linkify_message_text,
    record_chat_message,
)

User = get_user_model()
logger = logging.getLogger(__name__)


def serialize_message(message: Message) -> dict:
    """Helper to serialize a Message model instance into a standard JSON-compatible dict."""
    return {
        "id": message.id,
        "sender_id": message.sender_id,
        "sender_username": message.sender.username,
        "text": message.text,
        "rendered_text": linkify_message_text(message.text),
        "message_type": message.message_type,
        "metadata": message.metadata,
        "is_actionable": getattr(message, "is_actionable_event", False),
        "created_at": message.created_at.isoformat(),
    }


def _annotate_system_event_actionability(messages, now=None):
    """
    Annotates system_event Message instances with `is_actionable_event` so
    stale "Review Request" links are suppressed once bookings are resolved or past.
    """
    ref_now = now or timezone.now()
    booking_ids = {
        msg.metadata.get("booking_id")
        for msg in messages
        if msg.message_type == Message.MessageType.SYSTEM_EVENT
        and isinstance(msg.metadata, dict)
        and msg.metadata.get("booking_id")
    }
    bookings_by_id = Booking.objects.in_bulk(booking_ids) if booking_ids else {}

    for msg in messages:
        msg.is_actionable_event = False
        if msg.message_type != Message.MessageType.SYSTEM_EVENT or not isinstance(
            msg.metadata, dict
        ):
            continue
        booking = bookings_by_id.get(msg.metadata.get("booking_id"))
        if not booking:
            continue
        event_type = msg.metadata.get("event_type")
        if event_type == "booking_requested":
            msg.is_actionable_event = (
                booking.status == Booking.Status.PENDING and booking.start_at > ref_now
            )
        elif event_type == "cancellation_requested":
            msg.is_actionable_event = (
                booking.status == Booking.Status.CONFIRMED
                and booking.cancellation_requested
                and booking.end_at >= ref_now
            )


def _get_teacher_inbox_items(teacher_user, active_conversation=None, limit=None):
    """
    Helper to fetch and format active conversations for a teacher's split-view inbox list,
    ordered by last_message_at DESC. If an active conversation is open (even if uninitiated),
    it is included in the list so it can be highlighted.
    """
    if active_conversation:
        query = Q(teacher=teacher_user) & (
            Q(last_message_at__isnull=False) | Q(id=active_conversation.id)
        )
    else:
        query = Q(teacher=teacher_user, last_message_at__isnull=False)

    conversations = (
        Conversation.objects.filter(query)
        .select_related(
            "student",
            "student__student_profile",
            "teacher",
            "teacher__teacher_profile",
        )
        .order_by(F("last_message_at").desc(nulls_first=True), "-updated_at")
    )
    if limit is not None:
        conversations = conversations[:limit]

    user_tz_name = getattr(teacher_user, "timezone", "UTC") or "UTC"
    try:
        user_tz = ZoneInfo(user_tz_name)
    except Exception:
        user_tz = ZoneInfo("UTC")

    inbox_items = []
    for conv in conversations:
        counterpart = conv.get_counterpart(teacher_user)
        unread_count = conv.get_unread_count(teacher_user)
        local_last_message_at = None
        if conv.last_message_at:
            local_last_message_at = timezone.localtime(
                conv.last_message_at, user_tz
            ).replace(tzinfo=None)

        inbox_items.append(
            {
                "conversation": conv,
                "counterpart": counterpart,
                "unread_count": unread_count,
                "local_last_message_at": local_last_message_at,
            }
        )
    return inbox_items


def _extract_draft_param(request) -> str:
    """Extract and cap optional initial composer draft query text."""
    return (request.GET.get("draft") or "").strip()[:500]


def _render_conversation_detail(request, conversation):
    """
    Shared renderer for conversation timeline.
    - If student: renders full-width single-pane timeline.
    - If teacher: renders 2-pane split-view with active conversation highlighted in left list.
    Advances the viewer's read watermark for this conversation.
    """
    counterpart = conversation.get_counterpart(request.user)

    messages = list(conversation.messages.select_related("sender").order_by("-id")[:30])
    messages.reverse()

    if messages:
        latest_message = messages[-1]
        advance_watermark(conversation, request.user, latest_message.id)
    else:
        clear_digest_debounce_flag(request.user.id, conversation.id)

    is_student = request.user.role == User.Role.STUDENT
    counterpart_watermark = conversation.get_last_read_message_id(counterpart)

    oldest_initial_id = messages[0].id if messages else 0
    has_more_history = (
        conversation.messages.filter(id__lt=oldest_initial_id).exists()
        if oldest_initial_id
        else False
    )

    now = timezone.now()
    _annotate_system_event_actionability(messages, now=now)

    upcoming_booking = (
        Booking.objects.filter(
            student=conversation.student,
            teacher__user=conversation.teacher,
            status__in=[Booking.Status.CONFIRMED, Booking.Status.PENDING],
            end_at__gte=now,
        )
        .select_related("teacher", "teacher__user", "student")
        .order_by("start_at")
        .first()
    )

    is_prospective_student = (
        is_student
        and not Booking.objects.filter(
            student=request.user,
            status__in=[
                Booking.Status.CONFIRMED,
                Booking.Status.PENDING,
                Booking.Status.COMPLETED,
            ],
        ).exists()
    )

    conversations = []
    unresolved_guest_inquiry_count = 0
    if not is_student:
        conversations = _get_teacher_inbox_items(
            request.user, active_conversation=conversation
        )
        unresolved_guest_inquiry_count = get_unresolved_guest_inquiry_count(
            request.user
        )

    draft_message = _extract_draft_param(request)
    context = {
        "conversation": conversation,
        "counterpart": counterpart,
        "counterpart_watermark": counterpart_watermark,
        "messages": messages,
        "is_student": is_student,
        "is_prospective_student": is_prospective_student,
        "is_email_verified": request.user.is_email_verified,
        "has_more_history": has_more_history,
        "upcoming_booking": upcoming_booking,
        "conversations": conversations,
        "active_conversation": conversation,
        "draft_message": draft_message,
        "unresolved_guest_inquiry_count": unresolved_guest_inquiry_count,
        "active_messages_tab": "conversations",
    }
    return render(request, "chat/conversation_detail.html", context)


@login_required
@require_GET
def inbox_view(request):
    """
    Role-aware Conversation Inbox dispatcher:
    - For Students: Directly resolves the conversation with the workspace teacher
      (idempotently creating it if needed, gated by email verification) and renders
      the full-width single-pane conversation view.
    - For Teachers: Renders the 2-pane split-view inbox with the left conversation list
      and the right placeholder prompt ("Select a conversation to start messaging").
      Does NOT advance read watermarks for any conversation.
    """
    if request.user.role == User.Role.STUDENT:
        teacher_profile = (
            TeacherProfile.objects.filter(user__is_active=True)
            .select_related("user")
            .first()
        )
        if not teacher_profile:
            raise Http404("Teacher profile not found.")

        teacher_user = teacher_profile.user
        conversation = Conversation.objects.filter(
            student=request.user,
            teacher=teacher_user,
        ).first()

        if not conversation:
            if not request.user.is_email_verified:
                return render(
                    request,
                    "chat/unverified_prompt.html",
                    {"teacher_username": teacher_user.username},
                    status=403,
                )
            conversation, _ = get_or_create_conversation(
                student=request.user,
                teacher=teacher_user,
            )

        return _render_conversation_detail(request, conversation)

    # Teacher view:
    inbox_items = _get_teacher_inbox_items(request.user)
    context = {
        "conversations": inbox_items,
        "is_teacher": True,
        "active_conversation": None,
        "unresolved_guest_inquiry_count": get_unresolved_guest_inquiry_count(
            request.user
        ),
        "active_messages_tab": "conversations",
    }
    return render(request, "chat/inbox.html", context)


@teacher_required
@require_GET
def guest_inquiries_view(request):
    """Display Visitor Guest Inquiries inside Teacher Messages with status filtering."""
    status_filter = (request.GET.get("status") or "open").strip().lower()
    if status_filter not in {"open", "resolved", "all"}:
        status_filter = "open"

    base_qs = GuestInquiry.objects.filter(tenant__teacher_profile__user=request.user)
    open_count = base_qs.filter(is_resolved=False).count()
    resolved_count = base_qs.filter(is_resolved=True).count()
    total_count = open_count + resolved_count

    if status_filter == "open":
        inquiries = base_qs.filter(is_resolved=False).order_by("-created_at", "-id")
    elif status_filter == "resolved":
        inquiries = base_qs.filter(is_resolved=True).order_by(
            "-resolved_at", "-created_at", "-id"
        )
    else:
        inquiries = base_qs.order_by("is_resolved", "-created_at", "-id")

    context = {
        "inquiries": inquiries,
        "status_filter": status_filter,
        "open_count": open_count,
        "resolved_count": resolved_count,
        "total_count": total_count,
        "unresolved_guest_inquiry_count": open_count,
        "active_messages_tab": "inquiries",
        "is_teacher": True,
    }
    return render(request, "chat/guest_inquiries.html", context)


@teacher_required
@require_POST
def toggle_guest_inquiry_resolved_view(request, inquiry_id):
    """Toggle or set resolved status on an owned GuestInquiry inside Teacher Messages."""
    inquiry = get_object_or_404(
        GuestInquiry,
        pk=inquiry_id,
        tenant__teacher_profile__user=request.user,
    )
    action = (request.POST.get("action") or "").strip().lower()
    if action == "resolve":
        next_resolved = True
    elif action == "reopen":
        next_resolved = False
    else:
        next_resolved = not inquiry.is_resolved

    set_guest_inquiry_resolved(
        inquiry,
        actor=request.user,
        is_resolved=next_resolved,
    )

    messages.success(
        request,
        "Inquiry marked as resolved." if next_resolved else "Inquiry reopened.",
    )
    next_status = (request.POST.get("status") or "").strip().lower()
    target = reverse("chat:guest_inquiries")
    if next_status in {"open", "resolved", "all"}:
        target = f"{target}?{urlencode({'status': next_status})}"
    return redirect(target)


@login_required
@require_GET
def start_conversation(request, username):
    """
    Bidirectional entrypoint for students and teachers to start or resume a private conversation.
    - If caller is Student: Target must be an active, verified teacher. Caller must have a verified email.
    - If caller is Teacher: Target must be an active student.
    - Prevents self-messaging, role violations, and requests to non-existent/inactive users.
    Idempotently creates or resolves the Conversation and redirects to /messages/<conversation_id>/.
    """
    target_user = get_object_or_404(
        User,
        username__iexact=username,
        is_active=True,
    )

    if request.user.id == target_user.id:
        return HttpResponseForbidden(
            "You cannot initiate a conversation with yourself."
        )

    if request.user.role == User.Role.STUDENT:
        if target_user.role != User.Role.TEACHER:
            return HttpResponseForbidden(
                "Students can only initiate conversations with teachers."
            )
        if not target_user.is_email_verified:
            return HttpResponseForbidden("Target teacher is not verified.")
        if not request.user.is_email_verified:
            return render(
                request,
                "chat/unverified_prompt.html",
                {"teacher_username": target_user.username},
                status=403,
            )
        student = request.user
        teacher = target_user
    elif request.user.role == User.Role.TEACHER:
        if target_user.role != User.Role.STUDENT:
            return HttpResponseForbidden(
                "Teachers can only initiate conversations with students."
            )
        student = target_user
        teacher = request.user
    else:
        return HttpResponseForbidden("Unauthorized to initiate conversations.")

    try:
        conversation, _ = get_or_create_conversation(
            student=student,
            teacher=teacher,
        )
    except ValidationError as exc:
        logger.warning("Conversation creation validation failed: %s", exc)
        return HttpResponseForbidden("Cannot create conversation.")

    draft = _extract_draft_param(request)
    target_url = reverse(
        "chat:conversation_detail",
        kwargs={"conversation_id": conversation.id},
    )
    if draft:
        return redirect(f"{target_url}?{urlencode({'draft': draft})}")
    return redirect(target_url)


@login_required
@require_GET
def conversation_detail(request, conversation_id):
    """
    Displays the conversation timeline between student and teacher.
    Restricted to conversation participants.
    Advances the viewer's read watermark for this thread.
    - If student: renders full-width single-pane timeline.
    - If teacher: renders 2-pane split-view with active thread in right pane and highlighted in left list.
    """
    conversation = get_object_or_404(
        Conversation.objects.select_related(
            "student",
            "student__student_profile",
            "teacher",
            "teacher__teacher_profile",
        ),
        id=conversation_id,
    )

    if request.user not in (conversation.student, conversation.teacher):
        raise Http404("Conversation not found.")

    return _render_conversation_detail(request, conversation)


@login_required
@require_POST
def send_message_view(request, conversation_id):
    conversation = get_object_or_404(
        Conversation.objects.select_related(
            "student",
            "student__student_profile",
            "teacher",
            "teacher__teacher_profile",
        ),
        id=conversation_id,
    )

    if request.user not in (conversation.student, conversation.teacher):
        raise Http404("Conversation not found.")

    if not request.user.is_email_verified:
        return JsonResponse(
            {
                "error": "email_unverified",
                "message": "Please verify your email address to send messages.",
            },
            status=403,
        )

    client_ip = get_client_ip(request)
    allowed, retry_after = check_chat_rate_limit(user_id=request.user.id, ip=client_ip)
    if not allowed:
        return JsonResponse(
            {
                "error": "rate_limited",
                "retry_after": retry_after,
                "message": f"Too many messages. Please wait {retry_after} seconds.",
            },
            status=429,
        )

    raw_text = None
    if request.content_type == "application/json":
        try:
            body = json.loads(request.body.decode("utf-8"))
            raw_text = body.get("text")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse(
                {"error": "invalid_json", "message": "Invalid JSON body."}, status=400
            )
    else:
        raw_text = request.POST.get("text")

    if not raw_text or not raw_text.strip():
        return JsonResponse(
            {"error": "empty_text", "message": "Message text cannot be empty."},
            status=400,
        )

    if len(raw_text.strip()) > 2000:
        return JsonResponse(
            {
                "error": "text_too_long",
                "message": "Message text cannot exceed 2000 characters.",
            },
            status=400,
        )

    try:
        message = send_message(
            conversation=conversation,
            sender=request.user,
            text=raw_text,
        )
        record_chat_message(user_id=request.user.id, ip=client_ip)
    except ValidationError as exc:
        return JsonResponse(
            {"error": "validation_error", "message": str(exc)}, status=400
        )

    return JsonResponse(
        {
            "success": True,
            "message": serialize_message(message),
        }
    )


@login_required
@require_GET
def conversation_history(request, conversation_id):
    """
    Reverse pagination API returning older messages in JSON format.
    Accepts ?before=<message_id>.
    Returns up to 30 older messages ordered chronologically (oldest to newest within the chunk).
    """
    conversation = get_object_or_404(
        Conversation.objects.select_related(
            "student",
            "student__student_profile",
            "teacher",
            "teacher__teacher_profile",
        ),
        id=conversation_id,
    )

    if request.user not in (conversation.student, conversation.teacher):
        raise Http404("Conversation not found.")

    before_raw = request.GET.get("before")
    if not before_raw:
        return JsonResponse(
            {
                "error": "missing_before",
                "message": "Query parameter 'before' is required.",
            },
            status=400,
        )

    try:
        before_id = int(before_raw)
        if before_id <= 0:
            raise ValueError
    except (TypeError, ValueError):
        return JsonResponse(
            {
                "error": "invalid_before",
                "message": "Query parameter 'before' must be a positive integer.",
            },
            status=400,
        )

    PAGE_SIZE = 30
    # Fetch PAGE_SIZE + 1 messages with id < before_id in descending order to determine has_more
    older_messages_qs = (
        conversation.messages.filter(id__lt=before_id)
        .select_related("sender")
        .order_by("-id")[: PAGE_SIZE + 1]
    )
    raw_list = list(older_messages_qs)
    has_more = len(raw_list) > PAGE_SIZE
    messages_chunk = raw_list[:PAGE_SIZE]
    messages_chunk.reverse()  # Chronological order for prepending
    _annotate_system_event_actionability(messages_chunk)

    serialized = [serialize_message(msg) for msg in messages_chunk]

    return JsonResponse(
        {
            "messages": serialized,
            "has_more": has_more,
        }
    )


def _format_popover_message_preview(msg: Message) -> str:
    if msg.message_type != Message.MessageType.SYSTEM_EVENT:
        return msg.text
    meta = msg.metadata if isinstance(msg.metadata, dict) else {}
    event_labels = {
        "booking_requested": "Lesson request submitted",
        "booking_confirmed": "Lesson confirmed",
        "cancellation_requested": "Cancellation requested",
        "booking_cancelled": "Lesson cancelled",
    }
    return event_labels.get(meta.get("event_type"), "Booking update")


def _get_user_avatar_payload(target_user) -> dict:
    display_name = target_user.get_full_name() or getattr(target_user, "username", "")
    initial = display_name[0].upper() if display_name else "?"
    profile = getattr(target_user, "teacher_profile", None) or getattr(
        target_user, "student_profile", None
    )
    avatar_url = ""
    if profile and getattr(profile, "profile_picture", None):
        try:
            avatar_url = profile.profile_picture.url
        except (ValueError, AttributeError):
            avatar_url = ""
    return {
        "name": display_name,
        "initial": initial,
        "color": get_avatar_color(getattr(target_user, "id", 0)),
        "avatar_url": avatar_url,
    }


@login_required
@require_GET
def recent_popover_view(request):
    """
    Lightweight JSON endpoint for the topbar Quick Message Popover.
    Read-only: never advances read watermarks or creates conversations.
    """
    inbox_url = reverse("chat:inbox")
    unread_count = get_total_unread_chat_count(request.user)

    if request.user.role == User.Role.STUDENT:
        conv = (
            Conversation.objects.filter(student=request.user)
            .select_related("teacher", "teacher__teacher_profile")
            .order_by(F("last_message_at").desc(nulls_first=True), "-updated_at")
            .first()
        )
        messages_payload = []
        counterpart_name = ""
        if conv:
            counterpart_name = conv.teacher.get_full_name() or conv.teacher.username
            recent_msgs = list(
                conv.messages.select_related("sender").order_by("-id")[:4]
            )
            recent_msgs.reverse()
            for msg in recent_msgs:
                is_own = msg.sender_id == request.user.id
                messages_payload.append(
                    {
                        "id": msg.id,
                        "sender_name": "You" if is_own else counterpart_name,
                        "is_own": is_own,
                        "is_system_event": msg.message_type
                        == Message.MessageType.SYSTEM_EVENT,
                        "text": _format_popover_message_preview(msg),
                        "time_label": format_compact_relative_time(
                            msg.created_at, user=request.user
                        ),
                    }
                )
        return JsonResponse(
            {
                "role": "student",
                "unread_count": unread_count,
                "inbox_url": inbox_url,
                "counterpart_name": counterpart_name,
                "messages": messages_payload,
            }
        )

    if request.user.role == User.Role.TEACHER:
        items = _get_teacher_inbox_items(request.user, limit=5)
        threads_payload = []
        for item in items:
            conv = item["conversation"]
            avatar = _get_user_avatar_payload(item["counterpart"])
            threads_payload.append(
                {
                    "conversation_id": str(conv.id),
                    "counterpart_name": avatar["name"],
                    "avatar_url": avatar["avatar_url"],
                    "initial": avatar["initial"],
                    "color": avatar["color"],
                    "unread_count": item["unread_count"],
                    "time_label": format_compact_relative_time(
                        conv.last_message_at, user=request.user
                    ),
                    "snippet": conv.last_message_snippet or "No message text",
                    "url": reverse(
                        "chat:conversation_detail",
                        kwargs={"conversation_id": conv.id},
                    ),
                }
            )
        return JsonResponse(
            {
                "role": "teacher",
                "unread_count": unread_count,
                "inbox_url": inbox_url,
                "threads": threads_payload,
            }
        )

    return JsonResponse(
        {
            "role": "other",
            "unread_count": 0,
            "inbox_url": inbox_url,
            "messages": [],
            "threads": [],
        }
    )

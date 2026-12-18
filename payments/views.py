from datetime import timedelta
from decimal import Decimal
from typing import NamedTuple
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError
from django.db.models import Count, Sum
from django.http import HttpResponse, HttpResponseNotAllowed, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.decorators import (
    _is_ajax_or_json_request,
    student_required,
    teacher_required,
    terms_accepted_required,
)
from accounts.legal import get_default_tenant
from accounts.models import Tenant
from booking.models import Booking
from booking.services import DisputeConflictError, resolve_dispute
from packages.models import PackageOffer
from packages.services import list_resolvable_manual_topup_offers
from payments.exceptions import (
    ClaimRateLimitError,
    CryptoReviewConflictError,
    PayoutConflictError,
    PayoutInsufficientBalanceError,
    TopupOrderConflictError,
)
from payments.forms import (
    DUPLICATE_REFERENCE_ERROR,
    AssignCryptoDepositForm,
    CompletePayoutForm,
    DeclineTopUpClaimForm,
    ManualCryptoCreditForm,
    ManualTopUpForm,
    ReceivingAddressForm,
    RejectCryptoDepositForm,
    RejectPayoutForm,
    ResolveDisputeForm,
    StudentRefundRequestForm,
    StudentTopUpClaimForm,
    StudentTopUpInitiateForm,
)
from payments.models import (
    BlockchainScanState,
    Order,
    Payment,
    PaymentAddress,
    Payout,
)
from payments.providers.crypto_usdt import (
    ReviewReason,
    approve_crypto_deposit,
    assign_and_credit_crypto_deposit,
    get_crypto_review_capabilities,
    manual_credit_wrong_token_deposit,
    manual_override_crypto_deposit,
    parse_payment_verified_at,
    reject_crypto_deposit,
    reverify_pending_crypto_deposit,
)
from payments.services import (
    DEFAULT_RECEIVING_ADDRESS_PROVIDER,
    DUPLICATE_PAYOUT_EXTERNAL_REF_ERROR,
    attach_ledger_display_fields,
    attach_payout_display_fields,
    build_crypto_payment_status_payload,
    build_manual_external_id,
    build_tenant_ledger_csv,
    build_topup_order_payload,
    cancel_pending_topup_order,
    cancel_student_payout_request,
    create_payout_request,
    create_topup_order,
    decline_topup_claim,
    get_active_pending_order,
    get_dust_threshold,
    get_order_attempts_remaining,
    get_payout_by_raw_token,
    get_student_payout_sections,
    get_user_display_name,
    has_duplicate_payout_external_ref,
    inspect_payout_confirmation_state,
    is_crypto_ingestion_enabled,
    mark_payout_processing,
    process_manual_topup,
    release_payout,
    resolve_payment_student,
    settle_payout,
    submit_topup_claim,
    to_viewer_local,
    update_receiving_address,
    verify_and_reserve_payout,
)
from payments.txhash import format_short_txhash
from portfolio.analytics import get_visitor_id_from_request
from wallet.exceptions import WalletFrozenError
from wallet.models import LedgerEntry, Wallet
from wallet.services import get_student_wallet_snapshot

User = get_user_model()


def _get_tenant_for_teacher(teacher) -> Tenant:
    tenant, _ = Tenant.objects.get_or_create(
        teacher_profile=teacher,
        defaults={
            "name": get_user_display_name(teacher.user) or f"Teacher {teacher.id}",
        },
    )
    return tenant


def _format_remaining_countdown(
    deadline_at, now, *, expired_label: str = "Auto-expiring"
) -> str:
    if deadline_at is None:
        return "—"
    remaining_seconds = int((deadline_at - now).total_seconds())
    if remaining_seconds <= 0:
        return expired_label
    days, rem = divmod(remaining_seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days > 0:
        return f"{days}d {hours}h left"
    if hours > 0:
        return f"{hours}h {minutes}m left"
    return f"{max(minutes, 1)}m left"


def _attach_dispute_display_fields(
    disputes: list[Booking], viewer_tz: ZoneInfo
) -> None:
    now = timezone.now()
    dispute_window_days = getattr(settings, "DISPUTE_WINDOW_DAYS", 7)
    for booking in disputes:
        booking.local_start_at = to_viewer_local(booking.start_at, viewer_tz)
        booking.local_end_at = to_viewer_local(booking.end_at, viewer_tz)
        booking.local_dispute_opened_at = to_viewer_local(
            booking.dispute_opened_at, viewer_tz
        )
        deadline = (
            booking.dispute_opened_at + timedelta(days=dispute_window_days)
            if booking.dispute_opened_at
            else None
        )
        booking.dispute_deadline_iso = deadline.isoformat() if deadline else ""
        booking.dispute_countdown_label = _format_remaining_countdown(deadline, now)


def _attach_receiving_address_display_fields(
    tenant: Tenant, viewer_tz: ZoneInfo
) -> tuple[PaymentAddress | None, PaymentAddress | None]:
    now = timezone.now()
    addresses = list(
        PaymentAddress.objects.filter(
            tenant=tenant,
            provider=DEFAULT_RECEIVING_ADDRESS_PROVIDER,
            status__in=[
                PaymentAddress.Status.ACTIVE,
                PaymentAddress.Status.PENDING_ACTIVATION,
            ],
        ).order_by("-created_at", "-id")
    )
    active_addr = next(
        (a for a in addresses if a.status == PaymentAddress.Status.ACTIVE),
        None,
    )
    if active_addr is not None:
        active_addr.local_activates_at = to_viewer_local(
            active_addr.activates_at or active_addr.created_at, viewer_tz
        )

    pending_addr = next(
        (a for a in addresses if a.status == PaymentAddress.Status.PENDING_ACTIVATION),
        None,
    )
    if pending_addr is not None:
        pending_addr.local_activates_at = to_viewer_local(
            pending_addr.activates_at, viewer_tz
        )
        pending_addr.activates_at_iso = (
            pending_addr.activates_at.isoformat() if pending_addr.activates_at else ""
        )
        pending_addr.activation_countdown_label = _format_remaining_countdown(
            pending_addr.activates_at,
            now,
            expired_label="Activating soon",
        )

    return active_addr, pending_addr


_CRYPTO_REVIEW_REASON_LABELS: dict[str, str] = {
    ReviewReason.UNASSERTED.value: "Unclaimed Deposit",
    ReviewReason.WRONG_TOKEN.value: "Wrong Token",
    ReviewReason.MULTIPLE_TRANSFERS.value: "Multiple Transfers",
    ReviewReason.RETIRED_ADDRESS.value: "Previous Deposit Address",
    ReviewReason.PRE_ORDER_DEPOSIT.value: "Early Deposit",
    ReviewReason.EXPIRED_ORDER.value: "Expired Top-Up Order",
    ReviewReason.LATE_DEPOSIT.value: "Late Deposit",
    ReviewReason.UNDERPAYMENT.value: "Underpayment",
    ReviewReason.OVERPAYMENT.value: "Overpayment",
    ReviewReason.BELOW_MINIMUM.value: "Below Minimum",
    ReviewReason.ABOVE_CEILING.value: "Above Auto-Credit Limit",
    ReviewReason.FIRST_DEPOSIT.value: "First Deposit",
    ReviewReason.AUTO_CREDIT_DISABLED.value: "Manual Approval Required",
    ReviewReason.RPC_VERIFICATION_PENDING.value: "Waiting on Network Check",
    ReviewReason.VERIFIED_ON_CHAIN.value: "Verified On-Chain",
}


def _attach_crypto_review_display_fields(
    payments_list: list[Payment],
    viewer_tz: ZoneInfo,
) -> None:
    for item in payments_list:
        meta = item.raw_metadata if isinstance(item.raw_metadata, dict) else {}
        caps = get_crypto_review_capabilities(item)
        student = resolve_payment_student(item)
        item.student_display_name = (
            get_user_display_name(student)
            if student is not None
            else "Unclaimed Deposit"
        )
        item.student_email = student.email if student is not None else ""
        item.has_assigned_student = item.claimed_by_id is not None
        item.order_reference = (
            f"Order #{item.order_id} (${item.order.amount:.2f})"
            if item.order_id is not None and item.order is not None
            else "No matching top-up order"
        )
        item.review_reason = caps.review_reason
        item.review_reason_label = _CRYPTO_REVIEW_REASON_LABELS.get(
            caps.review_reason,
            caps.review_reason.replace("_", " ").title(),
        )
        item.is_wrong_token = caps.is_wrong_token
        item.is_verified = caps.is_verified
        verified_dt = parse_payment_verified_at(item)
        item.local_verified_at = (
            to_viewer_local(verified_dt, viewer_tz) if verified_dt is not None else None
        )
        item.token_symbol = str(
            meta.get("token_symbol")
            or ("ERC-20" if meta.get("wrong_token_type") == "erc20" else "")
        ).strip()
        item.raw_amount_display = str(meta.get("raw_amount") or "").strip()
        item.bscscan_url = (
            f"https://bscscan.com/tx/{item.txhash}" if item.txhash else ""
        )
        item.can_approve_1click = caps.can_approve_1click
        item.can_assign_student = caps.can_assign_student
        item.can_manual_credit_wrong_token = caps.can_manual_credit_wrong_token
        item.can_reverify = caps.can_reverify
        item.can_manual_override = caps.can_manual_override
        item.local_created_at = to_viewer_local(item.created_at, viewer_tz)


def _build_rpc_outage_advisory(viewer_tz: ZoneInfo) -> dict | None:
    scan_state = BlockchainScanState.objects.filter(
        provider=DEFAULT_RECEIVING_ADDRESS_PROVIDER
    ).first()
    if scan_state is None:
        return None

    now = timezone.now()
    lag_minutes_threshold = int(getattr(settings, "BSC_SCAN_LAG_ALERT_MINUTES", 15))
    is_failing = scan_state.consecutive_failures >= 3
    lag_minutes = None
    is_lagging = False
    if scan_state.last_scanned_block_time is not None:
        lag_delta = now - scan_state.last_scanned_block_time
        is_lagging = lag_delta > timedelta(minutes=lag_minutes_threshold)
        if is_lagging:
            lag_minutes = max(1, int(lag_delta.total_seconds() // 60))

    if not is_failing and not is_lagging:
        return None

    return {
        "consecutive_failures": scan_state.consecutive_failures,
        "is_failing": is_failing,
        "is_lagging": is_lagging,
        "lag_minutes": lag_minutes,
        "last_error": (scan_state.last_error or "").strip(),
        "local_last_scanned_block_time": to_viewer_local(
            scan_state.last_scanned_block_time, viewer_tz
        ),
    }


class TeacherActivitySpec(NamedTuple):
    label: str
    sign: str
    amount_css_class: str


_TEACHER_ACTIVITY_SPECS: dict[str, TeacherActivitySpec] = {
    LedgerEntry.EntryType.CREDIT: TeacherActivitySpec(
        "Wallet Top-Up", "+", "finance-amount-credit"
    ),
    LedgerEntry.EntryType.WAIVER: TeacherActivitySpec(
        "Penalty Waiver", "+", "finance-amount-credit"
    ),
    LedgerEntry.EntryType.ADJUSTMENT_CREDIT: TeacherActivitySpec(
        "Balance Credit", "+", "finance-amount-credit"
    ),
    LedgerEntry.EntryType.RESERVE: TeacherActivitySpec(
        "Lesson Hold", "", "finance-amount-debit"
    ),
    LedgerEntry.EntryType.RELEASE: TeacherActivitySpec(
        "Hold Released", "", "finance-amount-neutral"
    ),
    LedgerEntry.EntryType.CONSUME: TeacherActivitySpec(
        "Lesson Payment", "-", "finance-amount-debit"
    ),
    LedgerEntry.EntryType.PAYOUT_HOLD: TeacherActivitySpec(
        "Refund Hold", "", "finance-amount-debit"
    ),
    LedgerEntry.EntryType.PAYOUT_SETTLE: TeacherActivitySpec(
        "Refund Sent", "-", "finance-amount-debit"
    ),
    LedgerEntry.EntryType.PAYOUT_RELEASE: TeacherActivitySpec(
        "Refund Returned", "", "finance-amount-neutral"
    ),
    LedgerEntry.EntryType.ADJUSTMENT_DEBIT: TeacherActivitySpec(
        "Balance Debit", "-", "finance-amount-debit"
    ),
    LedgerEntry.EntryType.PACKAGE_LOCK: TeacherActivitySpec(
        "Package Lock", "", "finance-amount-neutral"
    ),
    LedgerEntry.EntryType.PACKAGE_CONSUME: TeacherActivitySpec(
        "Package Lesson", "-", "finance-amount-debit"
    ),
    LedgerEntry.EntryType.PACKAGE_CLAWBACK: TeacherActivitySpec(
        "Package Clawback", "-", "finance-amount-debit"
    ),
    LedgerEntry.EntryType.PACKAGE_RELEASE: TeacherActivitySpec(
        "Package Release", "", "finance-amount-neutral"
    ),
    LedgerEntry.EntryType.PACKAGE_WAIVER: TeacherActivitySpec(
        "Package Waiver", "+", "finance-amount-credit"
    ),
    LedgerEntry.EntryType.PACKAGE_EXPIRE_FORFEIT: TeacherActivitySpec(
        "Package Forfeit", "-", "finance-amount-debit"
    ),
}


def _format_short_reference(reference: str) -> str:
    if not reference:
        return ""
    if reference.lower().startswith("0x") and len(reference) >= 22:
        return format_short_txhash(reference)
    if len(reference) > 20:
        return f"{reference[:17]}..."
    return reference


def _attach_teacher_activity_display_fields(entries: list[LedgerEntry]) -> None:
    for entry in entries:
        spec = _TEACHER_ACTIVITY_SPECS.get(
            entry.entry_type,
            TeacherActivitySpec(
                entry.get_entry_type_display(), "", "finance-amount-debit"
            ),
        )
        entry.activity_label = spec.label
        entry.formatted_amount = f"{spec.sign}${entry.amount:.2f}"
        entry.amount_css_class = spec.amount_css_class
        entry.short_reference = _format_short_reference(
            getattr(entry, "display_reference", "") or ""
        )


_FINANCE_PARTIAL_TEMPLATES: dict[str, str] = {
    "overview_html": "payments/partials/_finance_overview.html",
    "crypto_review_html": "payments/partials/_finance_crypto_review_queue.html",
    "claims_html": "payments/partials/_finance_claims_queue.html",
    "payouts_html": "payments/partials/_finance_payouts_queue.html",
    "payout_history_html": "payments/partials/_finance_payout_history.html",
    "disputes_html": "payments/partials/_finance_disputes_queue.html",
    "ledger_html": "payments/partials/_finance_ledger_table.html",
}


def _build_finance_action_response(
    request,
    tenant: Tenant,
    teacher,
    *,
    message: str,
    partial_keys: tuple[str, ...],
    extra: dict | None = None,
) -> JsonResponse:
    """Build a synchronized Teacher Finance AJAX response with updated partials and Needs Action count."""
    viewer_tz = ZoneInfo(request.user.timezone)
    context = _build_finance_context(tenant, teacher, viewer_tz)
    payload: dict[str, object] = {
        "success": True,
        "message": message,
        "needs_action_count": context["needs_action_count"],
    }
    if extra:
        payload.update(extra)
    for key in partial_keys:
        payload[key] = render_to_string(
            _FINANCE_PARTIAL_TEMPLATES[key], context, request=request
        )
    return JsonResponse(payload)


def _build_finance_context(tenant: Tenant, teacher, viewer_tz: ZoneInfo) -> dict:
    wallet_aggs = Wallet.objects.filter(
        tenant=tenant,
        user__role=User.Role.STUDENT,
    ).aggregate(
        total_settled=Sum("settled_balance"),
        total_reserved=Sum("reserved_balance"),
        total_package=Sum("package_balance"),
    )
    total_settled = wallet_aggs["total_settled"] or Decimal("0.00")
    total_reserved = wallet_aggs["total_reserved"] or Decimal("0.00")
    total_package = wallet_aggs["total_package"] or Decimal("0.00")
    total_available = total_settled - total_reserved - total_package

    hold_aggs = Booking.objects.filter(
        teacher=teacher,
        payment_status=Booking.PaymentStatus.RESERVED,
        student_package__isnull=True,
    ).aggregate(
        active_holds_total=Sum("held_amount"),
        active_holds_count=Count("id"),
    )
    active_holds_total = hold_aggs["active_holds_total"] or Decimal("0.00")
    active_holds_count = hold_aggs["active_holds_count"] or 0

    recent_ledger_entries = list(
        LedgerEntry.objects.filter(tenant=tenant)
        .select_related("wallet", "wallet__user")
        .order_by("-created_at", "-id")[:25]
    )
    attach_ledger_display_fields(recent_ledger_entries, tenant, viewer_tz)
    _attach_teacher_activity_display_fields(recent_ledger_entries)

    claims_queue = list(
        Order.objects.filter(
            tenant=tenant,
            status=Order.Status.PENDING,
            claimed_paid_at__isnull=False,
        )
        .select_related("student")
        .order_by("-claimed_paid_at", "-created_at")
    )
    for claim in claims_queue:
        claim.local_claimed_paid_at = to_viewer_local(claim.claimed_paid_at, viewer_tz)
        claim.student_display_name = get_user_display_name(claim.student)
        claim.prefill_notes = f"Top-up claim for Order #{claim.id}"

    payouts_queue = list(
        Payout.objects.filter(
            tenant=tenant,
            status__in=[Payout.Status.REQUESTED, Payout.Status.PROCESSING],
        )
        .select_related("student")
        .order_by("created_at", "id")
    )
    attach_payout_display_fields(payouts_queue, tenant, viewer_tz)

    payouts_history = list(
        Payout.objects.filter(
            tenant=tenant,
            status__in=[Payout.Status.COMPLETED, Payout.Status.REJECTED],
        )
        .select_related("student")
        .order_by("-processed_at", "-created_at", "-id")[:25]
    )
    attach_payout_display_fields(
        payouts_history, tenant, viewer_tz, include_rejection_reasons=True
    )

    disputes_queue = list(
        Booking.objects.filter(
            teacher=teacher,
            status=Booking.Status.DISPUTING,
        )
        .select_related("student")
        .order_by("dispute_opened_at", "id")
    )
    _attach_dispute_display_fields(disputes_queue, viewer_tz)

    active_receiving_address, pending_receiving_address = (
        _attach_receiving_address_display_fields(tenant, viewer_tz)
    )

    crypto_review_queue = list(
        Payment.objects.filter(
            tenant=tenant,
            provider=DEFAULT_RECEIVING_ADDRESS_PROVIDER,
            status=Payment.Status.NEEDS_REVIEW,
        )
        .select_related("order", "claimed_by", "order__student")
        .order_by("-created_at", "-id")
    )
    _attach_crypto_review_display_fields(crypto_review_queue, viewer_tz)

    crypto_review_queue_count = len(crypto_review_queue)
    claims_count = len(claims_queue)
    payouts_queue_count = len(payouts_queue)
    disputes_queue_count = len(disputes_queue)
    needs_action_count = (
        crypto_review_queue_count
        + claims_count
        + payouts_queue_count
        + disputes_queue_count
    )
    attention_parts = []
    for count, singular, plural in (
        (crypto_review_queue_count, "deposit", "deposits"),
        (claims_count, "claim", "claims"),
        (payouts_queue_count, "refund", "refunds"),
        (disputes_queue_count, "dispute", "disputes"),
    ):
        if count > 0:
            attention_parts.append(f"{count} {singular if count == 1 else plural}")
    needs_action_subline = (
        " · ".join(attention_parts) if attention_parts else "All caught up"
    )

    return {
        "teacher": teacher,
        "tenant": tenant,
        "total_settled": total_settled,
        "total_reserved": total_reserved,
        "total_package": total_package,
        "total_available": total_available,
        "active_holds_total": active_holds_total,
        "active_holds_count": active_holds_count,
        "recent_ledger_entries": recent_ledger_entries,
        "claims_queue": claims_queue,
        "claims_count": claims_count,
        "crypto_review_queue": crypto_review_queue,
        "crypto_review_queue_count": crypto_review_queue_count,
        "crypto_ingestion_enabled": is_crypto_ingestion_enabled(tenant),
        "rpc_outage_advisory": _build_rpc_outage_advisory(viewer_tz),
        "payouts_queue": payouts_queue,
        "payouts_queue_count": payouts_queue_count,
        "payouts_history": payouts_history,
        "disputes_queue": disputes_queue,
        "disputes_queue_count": disputes_queue_count,
        "needs_action_count": needs_action_count,
        "needs_action_subline": needs_action_subline,
        "active_receiving_address": active_receiving_address,
        "pending_receiving_address": pending_receiving_address,
        "dust_threshold": get_dust_threshold(),
        "manual_topup_offer_data": _build_manual_topup_offer_data(tenant),
    }


def _build_manual_topup_offer_data(tenant: Tenant) -> dict:
    """Build lightweight active offer price metadata for the Manual Top-Up modal."""
    offer_data = {}
    for offer, resolved in list_resolvable_manual_topup_offers(tenant):
        offer_data[str(offer.id)] = {
            "id": offer.id,
            "title": offer.title,
            "total_price": f"{resolved.total_price:.2f}",
            "currency": tenant.default_currency,
            "is_private": offer.visibility == PackageOffer.Visibility.PRIVATE,
        }
    return offer_data


def _first_form_error(form) -> str:
    if "reference_id" in form.errors:
        return form.errors["reference_id"][0]
    for field_errors in form.errors.values():
        if field_errors:
            return field_errors[0]
    return "Please check the form inputs and try again."


@teacher_required
def teacher_finance_dashboard(request):
    teacher = request.user.teacher_profile
    tenant = _get_tenant_for_teacher(teacher)
    viewer_tz = ZoneInfo(request.user.timezone)
    context = _build_finance_context(tenant, teacher, viewer_tz)
    context["form"] = ManualTopUpForm(tenant=tenant)
    context["complete_payout_form"] = CompletePayoutForm()
    context["reject_payout_form"] = RejectPayoutForm()
    context["resolve_dispute_form"] = ResolveDisputeForm()
    context["receiving_address_form"] = ReceivingAddressForm()
    context["assign_crypto_form"] = AssignCryptoDepositForm()
    context["manual_crypto_credit_form"] = ManualCryptoCreditForm()
    context["reject_crypto_form"] = RejectCryptoDepositForm()
    context["decline_claim_form"] = DeclineTopUpClaimForm()
    raw_tab = (request.GET.get("tab") or "").strip().lower()
    raw_claim_id = (request.GET.get("claim_id") or "").strip()
    if raw_claim_id.isdigit():
        active_tab = "needs-action"
    elif raw_tab in ("history", "settings"):
        active_tab = raw_tab
    else:
        active_tab = "needs-action"
    context["active_tab"] = active_tab
    return render(request, "payments/teacher_finance.html", context)


@teacher_required
@require_POST
def manual_topup(request):
    teacher = request.user.teacher_profile
    tenant = _get_tenant_for_teacher(teacher)
    form = ManualTopUpForm(request.POST, tenant=tenant)

    if not form.is_valid():
        return JsonResponse(
            {
                "success": False,
                "error": _first_form_error(form),
                "errors": form.errors,
            },
            status=400,
        )

    cleaned = form.cleaned_data
    student = cleaned["student"]
    target_offer = cleaned.get("target_offer")
    amount = cleaned["amount"]
    reference_id = cleaned["reference_id"]
    notes = cleaned.get("notes", "")
    idempotency_key = cleaned.get("idempotency_key") or None

    try:
        payment = process_manual_topup(
            tenant=tenant,
            student=student,
            amount=amount,
            reference_id=reference_id,
            admin_user=request.user,
            notes=notes,
            idempotency_key=idempotency_key,
            target_offer=target_offer,
        )
    except IntegrityError:
        existing = Payment.objects.filter(
            external_id=build_manual_external_id(tenant.id, reference_id)
        ).first()
        existing_idem = (
            (existing.raw_metadata or {}).get("idempotency_key") if existing else None
        )
        if existing and idempotency_key and existing_idem == idempotency_key:
            payment = existing
        else:
            return JsonResponse(
                {
                    "success": False,
                    "error": DUPLICATE_REFERENCE_ERROR,
                    "errors": {"reference_id": [DUPLICATE_REFERENCE_ERROR]},
                },
                status=400,
            )
    except (WalletFrozenError, ValidationError) as exc:
        msg = _validation_error_message(exc)
        return JsonResponse(
            {"success": False, "error": msg, "errors": {"__all__": [msg]}},
            status=400,
        )

    student_name = get_user_display_name(student)
    student_package_id = (payment.raw_metadata or {}).get("student_package_id")
    extra = {"payment_id": payment.id}
    if student_package_id is not None:
        extra["student_package_id"] = student_package_id
        message = (
            f"Credited ${payment.net_amount:.2f} {payment.currency} to "
            f"{student_name} and activated package."
        )
    else:
        message = (
            f"Credited ${payment.net_amount:.2f} {payment.currency} to {student_name}."
        )
    return _build_finance_action_response(
        request,
        tenant,
        teacher,
        message=message,
        extra=extra,
        partial_keys=("overview_html", "ledger_html", "claims_html"),
    )


@teacher_required
@require_POST
def claim_decline(request, order_id: int):
    teacher = request.user.teacher_profile
    tenant = _get_tenant_for_teacher(teacher)
    order = get_object_or_404(
        Order.objects.select_related("student", "tenant"),
        pk=order_id,
        tenant=tenant,
    )

    form = DeclineTopUpClaimForm(request.POST)
    if not form.is_valid():
        return JsonResponse(
            {
                "success": False,
                "error": _first_form_error(form),
                "errors": form.errors,
            },
            status=400,
        )

    try:
        declined_order = decline_topup_claim(
            tenant=tenant,
            order=order,
            reason=form.cleaned_data["reason"],
            admin_user=request.user,
        )
    except PermissionDenied as exc:
        return JsonResponse(
            {"success": False, "error": str(exc) or "Permission denied."},
            status=403,
        )
    except TopupOrderConflictError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=409)
    except ValidationError as exc:
        msg = _validation_error_message(exc)
        return JsonResponse(
            {"success": False, "error": msg, "errors": {"reason": [msg]}},
            status=400,
        )

    student_name = get_user_display_name(declined_order.student)
    return _build_finance_action_response(
        request,
        tenant,
        teacher,
        message=f"Declined payment claim for Order #{declined_order.id} ({student_name}).",
        extra={
            "order_id": declined_order.id,
            "order_status": declined_order.status,
        },
        partial_keys=("overview_html", "claims_html"),
    )


def _get_tenant_payout_or_404(tenant: Tenant, payout_id: int) -> Payout:
    return get_object_or_404(
        Payout.objects.select_related("student", "tenant"),
        pk=payout_id,
        tenant=tenant,
    )


def _validation_error_message(exc: ValidationError) -> str:
    if hasattr(exc, "messages") and exc.messages:
        return exc.messages[0]
    if hasattr(exc, "message"):
        return exc.message
    return str(exc)


def _payout_action_success_response(
    request,
    tenant: Tenant,
    teacher,
    payout: Payout,
    message: str,
) -> JsonResponse:
    return _build_finance_action_response(
        request,
        tenant,
        teacher,
        message=message,
        extra={"payout_id": payout.id, "payout_status": payout.status},
        partial_keys=(
            "overview_html",
            "payouts_html",
            "payout_history_html",
            "ledger_html",
        ),
    )


def _run_payout_transition(
    request,
    payout_id: int,
    *,
    form_class=None,
    form_kwargs_fn=None,
    error_field: str = "__all__",
    action_fn,
    success_message_fn,
) -> JsonResponse:
    """Shared handler for teacher payout review queue POST transitions."""
    teacher = request.user.teacher_profile
    tenant = _get_tenant_for_teacher(teacher)
    payout = _get_tenant_payout_or_404(tenant, payout_id)

    cleaned_data = {}
    if form_class is not None:
        kwargs = form_kwargs_fn(payout) if form_kwargs_fn else {}
        form = form_class(request.POST, **kwargs)
        if not form.is_valid():
            return JsonResponse(
                {
                    "success": False,
                    "error": _first_form_error(form),
                    "errors": form.errors,
                },
                status=400,
            )
        cleaned_data = form.cleaned_data

    try:
        action_fn(tenant, payout, cleaned_data)
    except PayoutConflictError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=409)
    except IntegrityError as exc:
        is_duplicate_ref = "unique_payout_provider_external_ref" in str(exc) or (
            error_field == "txhash"
            and cleaned_data.get("txhash")
            and has_duplicate_payout_external_ref(
                provider=payout.provider,
                external_ref=cleaned_data["txhash"],
                exclude_payout_id=payout.pk,
            )
        )
        if is_duplicate_ref:
            return JsonResponse(
                {
                    "success": False,
                    "error": DUPLICATE_PAYOUT_EXTERNAL_REF_ERROR,
                    "errors": {"txhash": [DUPLICATE_PAYOUT_EXTERNAL_REF_ERROR]},
                },
                status=400,
            )
        raise
    except (PayoutInsufficientBalanceError, ValidationError) as exc:
        msg = _validation_error_message(exc)
        return JsonResponse(
            {"success": False, "error": msg, "errors": {error_field: [msg]}},
            status=400,
        )

    return _payout_action_success_response(
        request,
        tenant,
        teacher,
        payout,
        success_message_fn(tenant, payout),
    )


@teacher_required
@require_POST
def payout_mark_processing(request, payout_id: int):
    return _run_payout_transition(
        request,
        payout_id,
        action_fn=lambda tenant, payout, _: mark_payout_processing(
            tenant=tenant,
            payout=payout,
            admin_user=request.user,
        ),
        success_message_fn=lambda _tenant, payout: (
            f"Refund request #{payout.id} for {get_user_display_name(payout.student)} marked as processing."
        ),
    )


@teacher_required
@require_POST
def payout_complete(request, payout_id: int):
    return _run_payout_transition(
        request,
        payout_id,
        form_class=CompletePayoutForm,
        form_kwargs_fn=lambda payout: {"payout": payout},
        error_field="txhash",
        action_fn=lambda tenant, payout, data: settle_payout(
            tenant=tenant,
            payout=payout,
            external_ref=data["txhash"],
            admin_user=request.user,
        ),
        success_message_fn=lambda tenant, payout: (
            f"Completed refund #{payout.id} (${payout.amount_net:.2f} {tenant.default_currency}) "
            f"for {get_user_display_name(payout.student)}."
        ),
    )


@teacher_required
@require_POST
def payout_reject(request, payout_id: int):
    return _run_payout_transition(
        request,
        payout_id,
        form_class=RejectPayoutForm,
        error_field="reason",
        action_fn=lambda tenant, payout, data: release_payout(
            tenant=tenant,
            payout=payout,
            reason=data["reason"],
            admin_user=request.user,
        ),
        success_message_fn=lambda tenant, payout: (
            f"Declined refund request #{payout.id} and returned "
            f"${payout.amount_gross:.2f} {tenant.default_currency} "
            f"to {get_user_display_name(payout.student)}."
        ),
    )


@teacher_required
@require_POST
def dispute_resolve(request, booking_id: int):
    teacher = request.user.teacher_profile
    tenant = _get_tenant_for_teacher(teacher)
    booking = get_object_or_404(
        Booking.objects.select_related("student", "teacher__user"),
        pk=booking_id,
        teacher=teacher,
    )

    form = ResolveDisputeForm(request.POST)
    if not form.is_valid():
        return JsonResponse(
            {
                "success": False,
                "error": _first_form_error(form),
                "errors": form.errors,
            },
            status=400,
        )

    resolution = form.cleaned_data["resolution"]
    try:
        resolved_booking = resolve_dispute(
            tenant=tenant,
            booking=booking,
            teacher_user=request.user,
            resolution=resolution,
        )
    except DisputeConflictError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=409)
    except ValidationError as exc:
        msg = _validation_error_message(exc)
        return JsonResponse(
            {"success": False, "error": msg, "errors": {"__all__": [msg]}},
            status=400,
        )

    student_name = get_user_display_name(resolved_booking.student)
    if resolution == Booking.DisputeResolution.STUDENT_FAVOR:
        message = (
            f"Resolved dispute for Booking #{resolved_booking.id} in student favor; "
            f"released ${resolved_booking.held_amount:.2f} {tenant.default_currency} "
            f"to {student_name}."
        )
    else:
        message = (
            f"Resolved dispute for Booking #{resolved_booking.id} in teacher favor; "
            f"settled ${resolved_booking.held_amount:.2f} {tenant.default_currency}."
        )

    return _build_finance_action_response(
        request,
        tenant,
        teacher,
        message=message,
        extra={
            "booking_id": resolved_booking.id,
            "booking_status": resolved_booking.status,
            "dispute_resolution": resolved_booking.dispute_resolution,
        },
        partial_keys=("overview_html", "disputes_html", "ledger_html"),
    )


@teacher_required
@require_GET
def export_ledger_csv(request):
    teacher = request.user.teacher_profile
    tenant = _get_tenant_for_teacher(teacher)
    viewer_tz = ZoneInfo(request.user.timezone)
    csv_content = build_tenant_ledger_csv(tenant, viewer_tz)
    local_date = timezone.localtime(timezone.now(), viewer_tz).date().isoformat()
    response = HttpResponse(csv_content, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = (
        f'attachment; filename="ledger-export-{local_date}.csv"'
    )
    return response


@teacher_required
@require_POST
def receiving_address_update(request):
    teacher = request.user.teacher_profile
    tenant = _get_tenant_for_teacher(teacher)
    form = ReceivingAddressForm(request.POST)

    if not form.is_valid():
        return JsonResponse(
            {
                "success": False,
                "error": _first_form_error(form),
                "errors": form.errors,
            },
            status=400,
        )

    cleaned = form.cleaned_data
    try:
        address_obj = update_receiving_address(
            tenant=tenant,
            user=request.user,
            raw_address=cleaned["address"],
            current_password=cleaned["current_password"],
        )
    except PermissionDenied as exc:
        msg = str(exc) or "Incorrect password."
        return JsonResponse(
            {
                "success": False,
                "error": msg,
                "errors": {"current_password": [msg]},
            },
            status=403,
        )
    except ValidationError as exc:
        msg = _validation_error_message(exc)
        return JsonResponse(
            {
                "success": False,
                "error": msg,
                "errors": {"address": [msg]},
            },
            status=400,
        )
    except IntegrityError:
        msg = "This wallet address cannot be registered because it conflicts with an existing address."
        return JsonResponse(
            {
                "success": False,
                "error": msg,
                "errors": {"address": [msg]},
            },
            status=400,
        )

    viewer_tz = ZoneInfo(request.user.timezone)
    context = _build_finance_context(tenant, teacher, viewer_tz)
    if address_obj.status == PaymentAddress.Status.ACTIVE:
        message = (
            "Deposit wallet address activated immediately for BNB Smart Chain (BEP-20)."
        )
    else:
        message = (
            "Deposit wallet address change scheduled. It will activate after the 24-hour "
            "security cooldown."
        )

    return JsonResponse(
        {
            "success": True,
            "message": message,
            "address": address_obj.address,
            "address_status": address_obj.status,
            "activates_at_iso": (
                address_obj.activates_at.isoformat() if address_obj.activates_at else ""
            ),
            "receiving_address_html": render_to_string(
                "payments/partials/_finance_receiving_address.html",
                context,
                request=request,
            ),
        }
    )


def _get_tenant_crypto_payment_or_404(tenant: Tenant, payment_id: int) -> Payment:
    return get_object_or_404(
        Payment.objects.select_related("tenant", "order", "claimed_by"),
        pk=payment_id,
        tenant=tenant,
        provider=DEFAULT_RECEIVING_ADDRESS_PROVIDER,
    )


def _crypto_review_action_response(
    request,
    tenant: Tenant,
    teacher,
    payment: Payment,
    message: str,
) -> JsonResponse:
    return _build_finance_action_response(
        request,
        tenant,
        teacher,
        message=message,
        extra={"payment_id": payment.id, "payment_status": payment.status},
        partial_keys=(
            "overview_html",
            "crypto_review_html",
            "claims_html",
            "ledger_html",
        ),
    )


def _run_crypto_review_action(
    request,
    payment_id: int,
    *,
    form_class=None,
    form_kwargs_fn=None,
    action_fn,
    success_message_fn,
) -> JsonResponse:
    teacher = request.user.teacher_profile
    tenant = _get_tenant_for_teacher(teacher)
    payment = _get_tenant_crypto_payment_or_404(tenant, payment_id)

    cleaned_data = {}
    if form_class is not None:
        kwargs = form_kwargs_fn(payment) if form_kwargs_fn else {}
        form = form_class(request.POST, **kwargs)
        if not form.is_valid():
            return JsonResponse(
                {
                    "success": False,
                    "error": _first_form_error(form),
                    "errors": form.errors,
                },
                status=400,
            )
        cleaned_data = form.cleaned_data

    try:
        outcome = action_fn(tenant, payment, cleaned_data)
    except (CryptoReviewConflictError, TopupOrderConflictError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=409)
    except ValidationError as exc:
        msg = _validation_error_message(exc)
        return JsonResponse(
            {"success": False, "error": msg, "errors": {"__all__": [msg]}},
            status=400,
        )

    if isinstance(outcome, JsonResponse):
        return outcome

    return _crypto_review_action_response(
        request,
        tenant,
        teacher,
        outcome,
        success_message_fn(tenant, outcome),
    )


@teacher_required
@require_POST
def crypto_review_approve(request, payment_id: int):
    return _run_crypto_review_action(
        request,
        payment_id,
        action_fn=lambda tenant, payment, _: approve_crypto_deposit(
            tenant=tenant,
            payment=payment,
            admin_user=request.user,
        ),
        success_message_fn=lambda tenant, payment: (
            f"Approved and credited ${payment.net_amount:.2f} {tenant.default_currency} "
            f"to {get_user_display_name(resolve_payment_student(payment))}."
        ),
    )


@teacher_required
@require_POST
def crypto_review_assign(request, payment_id: int):
    return _run_crypto_review_action(
        request,
        payment_id,
        form_class=AssignCryptoDepositForm,
        action_fn=lambda tenant, payment, data: assign_and_credit_crypto_deposit(
            tenant=tenant,
            payment=payment,
            student=data["student"],
            admin_user=request.user,
        ),
        success_message_fn=lambda tenant, payment: (
            f"Assigned and credited ${payment.net_amount:.2f} {tenant.default_currency} "
            f"to {get_user_display_name(resolve_payment_student(payment))}."
        ),
    )


@teacher_required
@require_POST
def crypto_review_manual_credit(request, payment_id: int):
    return _run_crypto_review_action(
        request,
        payment_id,
        form_class=ManualCryptoCreditForm,
        form_kwargs_fn=lambda payment: {
            "require_student": payment.claimed_by_id is None
        },
        action_fn=lambda tenant, payment, data: manual_credit_wrong_token_deposit(
            tenant=tenant,
            payment=payment,
            amount=data["amount"],
            notes=data["notes"],
            admin_user=request.user,
            student=data.get("student"),
        ),
        success_message_fn=lambda tenant, payment: (
            f"Manually credited ${payment.net_amount:.2f} {tenant.default_currency} "
            f"to {get_user_display_name(resolve_payment_student(payment))}."
        ),
    )


@teacher_required
@require_POST
def crypto_review_reverify(request, payment_id: int):
    def _run_reverify(tenant: Tenant, payment: Payment, _data: dict):
        result = reverify_pending_crypto_deposit(
            tenant=tenant,
            payment=payment,
            admin_user=request.user,
        )
        if not result.resolved:
            return JsonResponse(
                {
                    "success": False,
                    "resolved": False,
                    "outcome": result.outcome.value if result.outcome else "",
                    "error": (
                        "Automatic network verification isn't complete yet. "
                        "Please try again shortly or use Approve Manually after confirming on BscScan."
                    ),
                },
                status=503,
            )
        return result.payment

    def _reverify_message(tenant: Tenant, updated: Payment) -> str:
        if updated.status == Payment.Status.FAILED:
            return f"Checked deposit #{updated.id}: marked Failed on BNB Smart Chain."
        if (updated.raw_metadata or {}).get(
            "review_reason"
        ) == ReviewReason.WRONG_TOKEN.value:
            return f"Checked deposit #{updated.id}: detected non-USDT transfer (Manual USD Credit enabled)."
        next_step = (
            "Ready for 1-click approval."
            if updated.claimed_by_id is not None
            else "Ready to assign student & credit."
        )
        return (
            f"Verified deposit #{updated.id} "
            f"(${updated.net_amount:.2f} {tenant.default_currency}). {next_step}"
        )

    return _run_crypto_review_action(
        request,
        payment_id,
        action_fn=_run_reverify,
        success_message_fn=_reverify_message,
    )


@teacher_required
@require_POST
def crypto_review_override(request, payment_id: int):
    return _run_crypto_review_action(
        request,
        payment_id,
        form_class=ManualCryptoCreditForm,
        form_kwargs_fn=lambda payment: {
            "require_student": payment.claimed_by_id is None
        },
        action_fn=lambda tenant, payment, data: manual_override_crypto_deposit(
            tenant=tenant,
            payment=payment,
            amount=data["amount"],
            notes=data["notes"],
            admin_user=request.user,
            student=data.get("student"),
        ),
        success_message_fn=lambda tenant, payment: (
            f"Manually approved and credited ${payment.net_amount:.2f} {tenant.default_currency} "
            f"to {get_user_display_name(resolve_payment_student(payment))}."
        ),
    )


@teacher_required
@require_POST
def crypto_review_reject(request, payment_id: int):
    return _run_crypto_review_action(
        request,
        payment_id,
        form_class=RejectCryptoDepositForm,
        action_fn=lambda tenant, payment, data: reject_crypto_deposit(
            tenant=tenant,
            payment=payment,
            reason=data["reason"],
            admin_user=request.user,
        ),
        success_message_fn=lambda _tenant, payment: (
            f"Rejected deposit #{payment.id}."
        ),
    )


def _run_checkout_initiate(fn):
    """Execute a checkout order initiator and map domain errors to JSON responses."""
    from packages.exceptions import PackageOfferNotFoundError

    try:
        return fn(), None
    except PackageOfferNotFoundError:
        return None, JsonResponse(
            {"success": False, "error": "Package offer not found."},
            status=404,
        )
    except TopupOrderConflictError as exc:
        return None, JsonResponse(
            {"success": False, "error": _validation_error_message(exc)},
            status=409,
        )
    except WalletFrozenError as exc:
        return None, JsonResponse(
            {"success": False, "error": str(exc)},
            status=403,
        )
    except ValidationError as exc:
        msg = _validation_error_message(exc)
        return None, JsonResponse(
            {"success": False, "error": msg, "errors": {"__all__": [msg]}},
            status=400,
        )


@student_required
@require_POST
@terms_accepted_required
def student_topup_initiate(request):
    """Create or reuse an unexpired PENDING top-up or checkout Order for the authenticated student."""
    from packages.services import (
        initiate_package_checkout,
        initiate_single_lesson_checkout,
    )

    tenant = get_default_tenant()
    if tenant is None:
        return JsonResponse(
            {"success": False, "error": "No active storefront tenant configured."},
            status=400,
        )

    order_purpose = (
        request.POST.get("order_purpose") or Order.Purpose.WALLET_TOPUP
    ).strip()
    if order_purpose not in Order.Purpose.values:
        return JsonResponse(
            {"success": False, "error": "Invalid order purpose."},
            status=400,
        )

    use_quick_fill_20 = str(
        request.POST.get("use_quick_fill_20", "")
    ).strip().lower() in ("1", "true", "yes", "on")
    visitor_id = get_visitor_id_from_request(request)

    reused = False
    if order_purpose == Order.Purpose.WALLET_TOPUP:
        existing_order = get_active_pending_order(tenant, request.user)
        if (
            existing_order is not None
            and existing_order.order_purpose == Order.Purpose.WALLET_TOPUP
        ):
            reused = True
            order = existing_order
        else:
            form = StudentTopUpInitiateForm(request.POST, tenant=tenant)
            if not form.is_valid():
                return JsonResponse(
                    {
                        "success": False,
                        "error": _first_form_error(form),
                        "errors": form.errors,
                    },
                    status=400,
                )
            order, err_resp = _run_checkout_initiate(
                lambda: create_topup_order(
                    tenant=tenant,
                    student=request.user,
                    amount=form.cleaned_data["amount"],
                    currency=tenant.default_currency,
                    visitor_id=visitor_id,
                )
            )
            if err_resp is not None:
                return err_resp
    elif order_purpose == Order.Purpose.PACKAGE_CHECKOUT:
        raw_offer_id = (request.POST.get("target_offer_id") or "").strip()
        try:
            offer_id = int(raw_offer_id)
        except (TypeError, ValueError):
            return JsonResponse(
                {
                    "success": False,
                    "error": "A valid target package offer is required.",
                },
                status=400,
            )
        if offer_id <= 0:
            return JsonResponse(
                {"success": False, "error": "Package offer not found."},
                status=404,
            )
        order, err_resp = _run_checkout_initiate(
            lambda: initiate_package_checkout(
                tenant=tenant,
                student=request.user,
                offer_id=offer_id,
                use_quick_fill_20=use_quick_fill_20,
                visitor_id=visitor_id,
            )
        )
        if err_resp is not None:
            return err_resp
    else:
        target_lesson_option = (request.POST.get("target_lesson_option") or "").strip()
        order, err_resp = _run_checkout_initiate(
            lambda: initiate_single_lesson_checkout(
                tenant=tenant,
                student=request.user,
                target_lesson_option=target_lesson_option,
                use_quick_fill_20=use_quick_fill_20,
                visitor_id=visitor_id,
            )
        )
        if err_resp is not None:
            return err_resp

    viewer_tz = ZoneInfo(getattr(request.user, "timezone", "UTC") or "UTC")
    payload = build_topup_order_payload(
        order, tenant, viewer_tz, include_instructions=True
    )
    payload["success"] = True
    payload["reused"] = reused
    return JsonResponse(payload)


def _run_student_order_action(request, order_id: int, action_fn):
    """Resolve tenant & order, run an order mutation, and map domain errors to JSON responses."""
    tenant = get_default_tenant()
    if tenant is None:
        return JsonResponse(
            {"success": False, "error": "No active storefront tenant configured."},
            status=400,
        )

    order = get_object_or_404(Order, pk=order_id)
    try:
        return action_fn(tenant, order)
    except PermissionDenied as exc:
        return JsonResponse(
            {"success": False, "error": str(exc) or "Permission denied."},
            status=403,
        )
    except TopupOrderConflictError as exc:
        return JsonResponse(
            {"success": False, "error": _validation_error_message(exc)},
            status=409,
        )
    except ClaimRateLimitError as exc:
        return JsonResponse(
            {
                "success": False,
                "error": _validation_error_message(exc),
                "retry_after": exc.retry_after_seconds,
            },
            status=429,
        )
    except ValidationError as exc:
        msg = _validation_error_message(exc)
        return JsonResponse(
            {"success": False, "error": msg, "errors": {"__all__": [msg]}},
            status=400,
        )


@student_required
@require_POST
@terms_accepted_required
def student_topup_claim(request, order_id: int):
    """Record a student's 'I Have Paid' claim on a pending top-up order."""
    viewer_tz = ZoneInfo(getattr(request.user, "timezone", "UTC") or "UTC")
    form = StudentTopUpClaimForm(request.POST, viewer_tz=viewer_tz)
    if not form.is_valid():
        return JsonResponse(
            {
                "success": False,
                "error": _first_form_error(form),
                "errors": form.errors,
            },
            status=400,
        )

    def perform_claim(tenant: Tenant, order: Order) -> JsonResponse:
        claimed_order = submit_topup_claim(
            tenant=tenant,
            student=request.user,
            order=order,
            txhash=form.cleaned_data["txhash"],
            paid_at=form.cleaned_data["paid_at"],
        )
        return JsonResponse(
            {
                "success": True,
                "order_id": claimed_order.id,
                "claimed_txhash": claimed_order.claimed_txhash,
                "message": (
                    "Your payment claim has been submitted. "
                    "The teacher will verify the deposit and credit your account shortly."
                ),
            }
        )

    return _run_student_order_action(request, order_id, perform_claim)


@student_required
@require_POST
@terms_accepted_required
def student_topup_cancel(request, order_id: int):
    """Cancel an unclaimed pending top-up order so the student can choose a new amount."""

    def perform_cancel(tenant: Tenant, order: Order) -> JsonResponse:
        cancelled_order = cancel_pending_topup_order(
            tenant=tenant,
            student=request.user,
            order=order,
        )
        return JsonResponse(
            {
                "success": True,
                "order_id": cancelled_order.id,
                "status": cancelled_order.status,
            }
        )

    return _run_student_order_action(request, order_id, perform_cancel)


def _handle_student_txid_submission(request, order_id: int, *, require_expired: bool):
    """Shared handler for active and late student TXID submissions."""

    def perform_submit(tenant: Tenant, order: Order) -> JsonResponse:
        if not is_crypto_ingestion_enabled(tenant):
            return JsonResponse(
                {
                    "success": False,
                    "error": (
                        "Automated TXID verification is not enabled for this workspace. "
                        "Please submit a manual claim instead."
                    ),
                },
                status=409,
            )

        is_expired_or_past_due = (
            order.status == Order.Status.EXPIRED or order.expires_at <= timezone.now()
        )
        if require_expired and not is_expired_or_past_due:
            raise TopupOrderConflictError(
                "Late TXID submission is only available for expired top-up orders."
            )
        if not require_expired and is_expired_or_past_due:
            raise TopupOrderConflictError(
                "This top-up order has expired. Please use Submit Late TXID."
            )

        from payments.providers.crypto_usdt import submit_txid_for_order

        try:
            result = submit_txid_for_order(
                tenant=tenant,
                student=request.user,
                order=order,
                raw_txhash=request.POST.get("txhash", ""),
            )
        except TopupOrderConflictError:
            raise
        except ValidationError as exc:
            order.refresh_from_db(fields=["txid_attempt_count"])
            msg = _validation_error_message(exc)
            return JsonResponse(
                {
                    "success": False,
                    "error": msg,
                    "errors": {"txhash": [msg]},
                    "attempts_remaining": get_order_attempts_remaining(order),
                },
                status=400,
            )

        status_payload = build_crypto_payment_status_payload(result.payment)
        return JsonResponse(
            {
                "success": True,
                "created": result.created,
                **status_payload,
            }
        )

    return _run_student_order_action(request, order_id, perform_submit)


@student_required
@require_POST
@terms_accepted_required
def student_topup_submit_txid(request, order_id: int):
    """Submit a BSC transaction hash for automated verification on an active top-up order."""
    return _handle_student_txid_submission(request, order_id, require_expired=False)


@student_required
@require_POST
@terms_accepted_required
def student_topup_submit_late_txid(request, order_id: int):
    """Submit a late BSC transaction hash for a recently expired top-up order."""
    return _handle_student_txid_submission(request, order_id, require_expired=True)


@student_required
@require_GET
def student_topup_payment_status(request, payment_id: int):
    """Return owner-scoped, user-safe JSON verification status for a crypto_usdt Payment."""
    tenant = get_default_tenant()
    if tenant is None:
        return JsonResponse(
            {"success": False, "error": "No active storefront tenant configured."},
            status=400,
        )

    payment = (
        Payment.objects.select_related("order")
        .filter(pk=payment_id, provider=DEFAULT_RECEIVING_ADDRESS_PROVIDER)
        .first()
    )
    if payment is None or payment.tenant_id != tenant.id:
        return JsonResponse(
            {"success": False, "error": "Payment not found."},
            status=404,
        )

    owner_id = (
        payment.order.student_id
        if payment.order_id is not None and payment.order is not None
        else payment.claimed_by_id
    )
    if owner_id is None or owner_id != request.user.id:
        return JsonResponse(
            {
                "success": False,
                "error": "You do not have permission to view this payment.",
            },
            status=403,
        )

    payload = build_crypto_payment_status_payload(payment)
    payload["success"] = True
    return JsonResponse(payload)


@student_required
@require_GET
@terms_accepted_required
def student_order_instructions(request, order_id: int):
    """Return owner-scoped deposit instructions (address + QR) for an active PENDING Order."""
    tenant = get_default_tenant()
    if tenant is None:
        return JsonResponse(
            {"success": False, "error": "No active storefront tenant configured."},
            status=400,
        )

    order = get_object_or_404(Order, pk=order_id, tenant=tenant)
    if order.student_id != request.user.id:
        return JsonResponse(
            {
                "success": False,
                "error": "You do not have permission to view this order.",
            },
            status=403,
        )
    if order.status != Order.Status.PENDING or order.expires_at <= timezone.now():
        return JsonResponse(
            {"success": False, "error": "This order is no longer active."},
            status=409,
        )

    viewer_tz = ZoneInfo(getattr(request.user, "timezone", "UTC") or "UTC")
    payload = build_topup_order_payload(
        order, tenant, viewer_tz, include_instructions=True
    )
    payload["success"] = True
    return JsonResponse(payload)


def _render_student_payouts_bundle(request, tenant: Tenant, user) -> tuple[str, int]:
    viewer_tz = ZoneInfo(getattr(user, "timezone", "UTC") or "UTC")
    active_student_payouts, past_student_payouts = get_student_payout_sections(
        tenant, user, viewer_tz
    )
    html = render_to_string(
        "wallet/partials/_student_payouts_list.html",
        {
            "active_student_payouts": active_student_payouts,
            "past_student_payouts": past_student_payouts,
        },
        request=request,
    )
    return html, len(active_student_payouts)


def _render_student_payouts_html(request, tenant: Tenant, user) -> str:
    html, _ = _render_student_payouts_bundle(request, tenant, user)
    return html


@student_required
@require_POST
def student_payout_request(request):
    """Stage 1: Validate student refund request, create PENDING_CONFIRMATION payout, and send confirmation email."""
    tenant = get_default_tenant()
    if tenant is None:
        return JsonResponse(
            {"success": False, "error": "No active storefront tenant configured."},
            status=400,
        )

    snapshot = get_student_wallet_snapshot(request.user, request=request)
    if snapshot.is_frozen:
        msg = "Your wallet is currently frozen. New refund requests are paused."
        return JsonResponse(
            {"success": False, "error": msg, "errors": {"__all__": [msg]}},
            status=400,
        )

    form = StudentRefundRequestForm(
        request.POST,
        available_balance=snapshot.available_balance,
    )
    if not form.is_valid():
        return JsonResponse(
            {
                "success": False,
                "error": _first_form_error(form),
                "errors": form.errors,
            },
            status=400,
        )

    cleaned = form.cleaned_data
    try:
        payout = create_payout_request(
            tenant=tenant,
            student=request.user,
            amount_gross=cleaned["amount"],
            destination=cleaned["destination"],
            notes=cleaned["notes"],
        )
    except (PayoutInsufficientBalanceError, WalletFrozenError, ValidationError) as exc:
        msg = _validation_error_message(exc)
        return JsonResponse(
            {"success": False, "error": msg, "errors": {"__all__": [msg]}},
            status=400,
        )

    confirmation_hours = getattr(settings, "PAYOUT_CONFIRMATION_HOURS", 24)
    notice = (
        f"We have sent a confirmation link to your email. "
        f"You must confirm this request within {confirmation_hours} hours."
    )
    payouts_html, active_payouts_count = _render_student_payouts_bundle(
        request, tenant, request.user
    )
    return JsonResponse(
        {
            "success": True,
            "payout_id": payout.id,
            "status": payout.status,
            "amount_gross": f"{payout.amount_gross:.2f}",
            "currency": tenant.default_currency,
            "message": notice,
            "payouts_html": payouts_html,
            "active_payouts_count": active_payouts_count,
        }
    )


def _render_payout_confirm_result(
    request,
    mode: str,
    *,
    payout: Payout | None = None,
    currency: str = "USD",
    raw_token: str = "",
    error_message: str = "",
    status: int = 200,
):
    return render(
        request,
        "wallet/payout_confirm_result.html",
        {
            "mode": mode,
            "payout": payout,
            "currency": currency,
            "raw_token": raw_token,
            "error_message": error_message,
            "confirmation_hours": getattr(settings, "PAYOUT_CONFIRMATION_HOURS", 24),
        },
        status=status,
    )


@student_required
def student_payout_confirm(request, raw_token: str):
    """
    Stage 2 confirmation landing view:
    - GET: Safe preview without mutating state (protects against email link scanners).
    - POST: Verifies token, locks Wallet -> Payout, places PAYOUT_HOLD, and queues for teacher review.
    """
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    tenant = get_default_tenant()
    if tenant is None:
        return _render_payout_confirm_result(
            request,
            "invalid",
            error_message="No active storefront tenant configured.",
            status=400,
        )

    payout = get_payout_by_raw_token(tenant=tenant, raw_token=raw_token)
    inspection = inspect_payout_confirmation_state(
        tenant=tenant,
        payout=payout,
        user=request.user,
    )
    state = inspection["state"]
    currency = tenant.default_currency

    if request.method == "GET":
        if state == "ready":
            return _render_payout_confirm_result(
                request,
                "preview",
                payout=payout,
                currency=currency,
                raw_token=raw_token,
            )
        if state == "already_confirmed":
            return _render_payout_confirm_result(
                request,
                "already_confirmed",
                payout=payout,
                currency=currency,
            )
        return _render_payout_confirm_result(
            request,
            state,
            payout=payout,
            currency=currency,
            status=400,
        )

    # POST: execute state mutation under row locks
    if payout is None:
        return _render_payout_confirm_result(
            request, "invalid", currency=currency, status=400
        )

    if state == "already_confirmed":
        return _render_payout_confirm_result(
            request, "already_confirmed", payout=payout, currency=currency
        )

    try:
        verify_and_reserve_payout(
            tenant=tenant,
            payout=payout,
            raw_token=raw_token,
        )
    except WalletFrozenError as exc:
        return _render_payout_confirm_result(
            request,
            "frozen",
            payout=payout,
            currency=currency,
            error_message=str(exc),
            status=400,
        )
    except PayoutInsufficientBalanceError as exc:
        return _render_payout_confirm_result(
            request,
            "insufficient_balance",
            payout=payout,
            currency=currency,
            error_message=str(exc),
            status=400,
        )
    except ValidationError as exc:
        payout.refresh_from_db()
        if payout.status in (
            Payout.Status.REQUESTED,
            Payout.Status.PROCESSING,
            Payout.Status.COMPLETED,
        ):
            return _render_payout_confirm_result(
                request, "already_confirmed", payout=payout, currency=currency
            )

        msg = _validation_error_message(exc)
        is_expired = payout.status == Payout.Status.EXPIRED or (
            payout.confirmation_expires_at is not None
            and timezone.now() > payout.confirmation_expires_at
        )
        mode = (
            "expired"
            if is_expired
            else (
                "cancelled"
                if payout.status in (Payout.Status.CANCELLED, Payout.Status.REJECTED)
                else "invalid"
            )
        )
        return _render_payout_confirm_result(
            request,
            mode,
            payout=payout,
            currency=currency,
            error_message=msg,
            status=400,
        )

    return _render_payout_confirm_result(
        request, "confirmed", payout=payout, currency=currency
    )


@student_required
@require_POST
def student_payout_cancel(request, payout_id: int):
    """Allow an authenticated student to cancel their own PENDING_CONFIRMATION or REQUESTED payout."""
    tenant = get_default_tenant()
    if tenant is None:
        return JsonResponse(
            {"success": False, "error": "No active storefront tenant configured."},
            status=400,
        )

    payout = get_object_or_404(
        Payout.objects.select_related("student", "tenant"),
        pk=payout_id,
        tenant=tenant,
    )

    try:
        cancelled_payout = cancel_student_payout_request(
            tenant=tenant,
            payout=payout,
            user=request.user,
        )
    except PermissionDenied as exc:
        if _is_ajax_or_json_request(request):
            return JsonResponse(
                {"success": False, "error": str(exc) or "Permission denied."},
                status=403,
            )
        raise
    except PayoutConflictError as exc:
        return JsonResponse(
            {"success": False, "error": str(exc)},
            status=409,
        )

    if getattr(cancelled_payout, "released_hold", False):
        message = (
            f"Refund request #{cancelled_payout.id} cancelled and "
            f"${cancelled_payout.amount_gross:.2f} {tenant.default_currency} "
            f"released back to your available balance."
        )
    else:
        message = f"Refund request #{cancelled_payout.id} cancelled."

    if not _is_ajax_or_json_request(request):
        messages.success(request, message)
        return redirect("wallet:student_wallet")

    request._student_wallet_snapshot = None
    snapshot = get_student_wallet_snapshot(request.user, request=request)
    payouts_html, active_payouts_count = _render_student_payouts_bundle(
        request, tenant, request.user
    )
    return JsonResponse(
        {
            "success": True,
            "payout_id": cancelled_payout.id,
            "status": cancelled_payout.status,
            "message": message,
            "available_balance": f"{snapshot.available_balance:.2f}",
            "reserved_balance": f"{snapshot.reserved_balance:.2f}",
            "settled_balance": f"{snapshot.settled_balance:.2f}",
            "payouts_html": payouts_html,
            "active_payouts_count": active_payouts_count,
        }
    )

import json
import time
import uuid
from datetime import datetime
from datetime import time as dt_time
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Tenant, TermsAcceptance, User
from accounts.tests.base import RoleTestCase
from accounts.tokens import email_verification_token_generator
from booking.models import Booking, RegularAvailability
from booking.services import create_booking_with_hold, resolve_dispute
from booking.tasks import auto_complete_lessons_task
from chat.services import build_guest_inquiry_timing_token
from packages.models import PackageOffer
from payments.models import Order, PaymentAddress
from payments.services import (
    create_topup_order,
    mark_payment_successful,
    process_manual_topup,
)


class VisitorCookieTests(RoleTestCase):
    def test_public_storefront_pages_issue_and_preserve_visitor_id_cookie(self):
        home_res = self.anon_client.get(reverse("portfolio:landing_page"))
        self.assertEqual(home_res.status_code, 200)
        self.assertIn("visitor_id", home_res.cookies)
        self.assertIn("csrftoken", home_res.cookies)

        raw_visitor_id = home_res.cookies["visitor_id"].value
        parsed_uuid = uuid.UUID(raw_visitor_id)
        self.assertEqual(str(parsed_uuid), raw_visitor_id)
        self.assertTrue(home_res.cookies["visitor_id"]["httponly"])
        self.assertEqual(home_res.cookies["visitor_id"]["samesite"], "Lax")

        book_res = self.anon_client.get(reverse("portfolio:availability_preview"))
        self.assertEqual(book_res.status_code, 200)
        self.assertEqual(
            self.anon_client.cookies["visitor_id"].value,
            raw_visitor_id,
        )
        # Should not rotate an already-valid cookie on subsequent visits
        self.assertNotIn("visitor_id", book_res.cookies)

    def test_invalid_visitor_id_cookie_is_replaced_with_valid_uuid(self):
        self.anon_client.cookies["visitor_id"] = "not-a-valid-uuid"
        res = self.anon_client.get(reverse("portfolio:landing_page"))
        self.assertEqual(res.status_code, 200)
        self.assertIn("visitor_id", res.cookies)
        replaced = res.cookies["visitor_id"].value
        self.assertNotEqual(replaced, "not-a-valid-uuid")
        self.assertEqual(str(uuid.UUID(replaced)), replaced)

    def test_teacher_visit_does_not_issue_visitor_cookie(self):
        res = self.teacher_client.get(reverse("portfolio:landing_page"))
        self.assertEqual(res.status_code, 200)
        self.assertNotIn("visitor_id", res.cookies)


class FunnelBeaconEndpointTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)

    def setUp(self):
        super().setUp()
        self.url = reverse("portfolio:record_funnel_event")

    def _csrf_client(self, *, user=None):
        client = Client(enforce_csrf_checks=True)
        if user is not None:
            client.force_login(user)
        home_res = client.get(reverse("portfolio:landing_page"))
        csrf_token = home_res.cookies["csrftoken"].value
        visitor_id = home_res.cookies["visitor_id"].value
        return client, csrf_token, visitor_id

    def test_beacon_requires_valid_csrf_token(self):
        csrf_client = Client(enforce_csrf_checks=True)
        res = csrf_client.post(
            self.url,
            data={"event_name": "landing_view"},
        )
        self.assertEqual(res.status_code, 403)

    def test_send_beacon_form_urlencoded_and_fetch_json_record_events_with_dedupe(self):
        from portfolio.models import FunnelEvent

        client, csrf_token, visitor_id = self._csrf_client()

        # 1. sendBeacon-style form-urlencoded payload with csrfmiddlewaretoken
        res1 = client.post(
            self.url,
            data={
                "csrfmiddlewaretoken": csrf_token,
                "event_name": "landing_view",
                "utm_source": "instagram",
                "referrer_domain": "l.instagram.com",
            },
        )
        self.assertEqual(res1.status_code, 201)
        self.assertTrue(res1.json()["recorded"])

        # Same-day repeat landing_view is deduplicated
        res2 = client.post(
            self.url,
            data={
                "csrfmiddlewaretoken": csrf_token,
                "event_name": "landing_view",
                "utm_source": "instagram",
                "referrer_domain": "l.instagram.com",
            },
        )
        self.assertEqual(res2.status_code, 200)
        self.assertFalse(res2.json()["recorded"])
        self.assertTrue(res2.json()["deduped"])

        # 2. fetch keepalive JSON fallback with X-CSRFToken header
        res3 = client.post(
            self.url,
            data=json.dumps(
                {
                    "event_name": "availability_preview_view",
                    "utm_source": "line",
                    "referrer_domain": "line.me",
                }
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(res3.status_code, 201)

        # 3. slot_clicked is NOT daily-deduped (multiple slot clicks record)
        for source in ("home_strip", "availability_preview"):
            click_res = client.post(
                self.url,
                data={
                    "csrfmiddlewaretoken": csrf_token,
                    "event_name": "slot_clicked",
                    "metadata": json.dumps(
                        {"lesson_option": "trial", "source": source}
                    ),
                },
            )
            self.assertEqual(click_res.status_code, 201)

        events = FunnelEvent.objects.filter(
            tenant=self.tenant, visitor_id=uuid.UUID(visitor_id)
        ).order_by("id")
        self.assertEqual(
            list(events.values_list("event_name", flat=True)),
            [
                "landing_view",
                "availability_preview_view",
                "slot_clicked",
                "slot_clicked",
            ],
        )
        self.assertEqual(events[0].utm_source, "instagram")
        self.assertEqual(events[0].referrer_domain, "l.instagram.com")
        self.assertEqual(
            events[2].metadata,
            {"lesson_option": "trial", "source": "home_strip"},
        )

        # Next UTC day allows a fresh landing_view for the same visitor
        first_view = events[0]
        yesterday = timezone.now() - timedelta(days=1)
        FunnelEvent.objects.filter(pk=first_view.pk).update(
            created_at=yesterday,
            event_date=yesterday.date(),
        )
        res_today = client.post(
            self.url,
            data={
                "csrfmiddlewaretoken": csrf_token,
                "event_name": "landing_view",
            },
        )
        self.assertEqual(res_today.status_code, 201)
        self.assertEqual(
            FunnelEvent.objects.filter(
                tenant=self.tenant,
                visitor_id=uuid.UUID(visitor_id),
                event_name="landing_view",
            ).count(),
            2,
        )

    def test_beacon_rejects_backend_events_pii_and_oversized_payloads(self):
        from portfolio.models import FunnelEvent

        client, csrf_token, _ = self._csrf_client()

        # Backend-only event spoof attempt
        spoof_res = client.post(
            self.url,
            data=json.dumps({"event_name": "payment_completed"}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(spoof_res.status_code, 400)

        # PII key in metadata
        pii_key_res = client.post(
            self.url,
            data=json.dumps(
                {
                    "event_name": "slot_clicked",
                    "metadata": {"email": "student@example.com"},
                }
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(pii_key_res.status_code, 400)

        # Email PII disguised inside allowed key / utm_source / referrer_domain
        pii_val_res = client.post(
            self.url,
            data=json.dumps(
                {
                    "event_name": "landing_view",
                    "utm_source": "student@example.com",
                }
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(pii_val_res.status_code, 400)

        full_url_ref_res = client.post(
            self.url,
            data=json.dumps(
                {
                    "event_name": "landing_view",
                    "referrer_domain": "https://evil.example.com/secret?token=123",
                }
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(full_url_ref_res.status_code, 400)

        # Oversized metadata / body (>2048 bytes)
        oversized_res = client.post(
            self.url,
            data=json.dumps(
                {
                    "event_name": "slot_clicked",
                    "utm_source": "a" * 3000,
                }
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(oversized_res.status_code, 400)

        # Duplicate keys or oversized form-urlencoded body without relying on CONTENT_LENGTH
        dup_key_res = client.post(
            self.url,
            data=urlencode(
                [
                    ("csrfmiddlewaretoken", csrf_token),
                    ("event_name", "landing_view"),
                    ("utm_source", "ig"),
                    ("utm_source", "fb"),
                ]
            ),
            content_type="application/x-www-form-urlencoded",
        )
        self.assertEqual(dup_key_res.status_code, 400)

        oversized_form_res = client.post(
            self.url,
            data=urlencode(
                {
                    "csrfmiddlewaretoken": csrf_token,
                    "event_name": "landing_view",
                    "utm_source": "x" * 2100,
                }
            ),
            content_type="application/x-www-form-urlencoded",
        )
        self.assertEqual(oversized_form_res.status_code, 400)
        self.assertEqual(FunnelEvent.objects.count(), 0)

    def test_teacher_beacon_is_ignored_without_persisting_event(self):
        from portfolio.models import FunnelEvent

        res = self.teacher_client.post(
            self.url,
            data=json.dumps({"event_name": "landing_view"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.json()["recorded"])
        self.assertEqual(FunnelEvent.objects.count(), 0)


class BackendFunnelLifecycleTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.teacher.lesson_price = Decimal("40.00")
        cls.teacher.lesson_price_25 = Decimal("22.00")
        cls.teacher.offers_trial = True
        cls.teacher.trial_price = None
        cls.teacher.save()
        cls.teacher_user.timezone = "UTC"
        cls.teacher_user.save(update_fields=["timezone"])

        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)
        cls.tenant.payments_enabled = True
        cls.tenant.save(update_fields=["payments_enabled"])

        PaymentAddress.objects.create(
            tenant=cls.tenant,
            provider="crypto_usdt",
            address="0x1111111111111111111111111111111111111111",
            status=PaymentAddress.Status.ACTIVE,
        )
        cls.offer = PackageOffer.objects.create(
            tenant=cls.tenant,
            teacher=cls.teacher,
            title="5-Pack 50m",
            lesson_format=PackageOffer.LessonFormat.ONE_ON_ONE,
            duration_minutes=50,
            lesson_count=5,
            discount_percent=Decimal("10.00"),
            validity_days=90,
            visibility=PackageOffer.Visibility.PUBLIC,
            is_active=True,
        )

    def setUp(self):
        super().setUp()
        cache.clear()
        self.future_day = timezone.localdate() + timedelta(days=2)
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=self.future_day.weekday(),
            start_time=dt_time(9, 0),
            end_time=dt_time(17, 0),
        )

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def test_guest_inquiry_emits_guest_inquiry_sent_with_visitor_id(self):
        from portfolio.models import FunnelEvent

        home_res = self.anon_client.get(reverse("portfolio:landing_page"))
        visitor_id = uuid.UUID(home_res.cookies["visitor_id"].value)

        with self.captureOnCommitCallbacks(execute=True):
            res = self.anon_client.post(
                reverse("portfolio:submit_guest_inquiry"),
                {
                    "name": "Alex Chen",
                    "contact": "alex@example.com",
                    "topic": "alternative_payment",
                    "message": "Can I pay via bank transfer?",
                    "website": "",
                    "timing_token": build_guest_inquiry_timing_token(
                        issued_at=time.time() - 10
                    ),
                },
                REMOTE_ADDR="203.0.113.20",
            )
        self.assertEqual(res.status_code, 201)

        event = FunnelEvent.objects.get(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.GUEST_INQUIRY_SENT,
        )
        self.assertEqual(event.visitor_id, visitor_id)
        self.assertIsNone(event.user)
        self.assertEqual(event.metadata, {"topic": "alternative_payment"})

    def test_signup_verify_booking_trial_order_and_payment_carry_visitor_id(self):
        from portfolio.models import FunnelEvent

        # 1. Visitor hits landing page (sets visitor_id cookie)
        home_res = self.anon_client.get(reverse("portfolio:landing_page"))
        visitor_id = uuid.UUID(home_res.cookies["visitor_id"].value)

        # 2. Student signs up -> signup_completed linked to visitor_id & new user
        with self.captureOnCommitCallbacks(execute=True):
            signup_res = self.anon_client.post(
                reverse("accounts:student_signup"),
                {
                    "first_name": "Mei",
                    "last_name": "Lin",
                    "email": "mei.funnel@example.com",
                    "password1": "StrongPass#2026!",
                    "timezone": "Asia/Taipei",
                },
                REMOTE_ADDR="203.0.113.21",
            )
        self.assertEqual(signup_res.status_code, 302)
        new_student = User.objects.get(email="mei.funnel@example.com")

        signup_ev = FunnelEvent.objects.get(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.SIGNUP_COMPLETED,
            user=new_student,
        )
        self.assertEqual(signup_ev.visitor_id, visitor_id)

        # 3. Cross-device email verification (fresh client without visitor_id cookie)
        token = email_verification_token_generator.make_token(new_student)
        verify_url = reverse("accounts:verify_email", kwargs={"token": token})
        phone_client = self.client_class()
        verify_res = phone_client.post(verify_url)
        self.assertEqual(verify_res.status_code, 302)

        # Repeat POST after already verified must NOT duplicate email_verified
        phone_client.post(verify_url)

        verified_events = FunnelEvent.objects.filter(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.EMAIL_VERIFIED,
            user=new_student,
        )
        self.assertEqual(verified_events.count(), 1)
        self.assertEqual(verified_events.first().visitor_id, visitor_id)

        # 4. Student accepts terms & books a trial slot -> booking_requested
        TermsAcceptance.objects.create(
            tenant=self.tenant,
            user=new_student,
            version="2026.2",
            ip_address="203.0.113.21",
        )
        slot_start = datetime.combine(
            self.future_day, dt_time(10, 0), tzinfo=ZoneInfo("UTC")
        )
        with self.captureOnCommitCallbacks(execute=True):
            book_res = self.anon_client.post(
                reverse("booking:book_slot"),
                {
                    "start_at": slot_start.isoformat(),
                    "lesson_option": "trial",
                },
                REMOTE_ADDR="203.0.113.21",
            )
        self.assertEqual(book_res.status_code, 200)
        booking_id = book_res.json()["booking_id"]

        booking_ev = FunnelEvent.objects.get(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.BOOKING_REQUESTED,
            user=new_student,
        )
        self.assertEqual(booking_ev.visitor_id, visitor_id)
        self.assertEqual(booking_ev.metadata.get("lesson_type"), "trial")

        # 5. Teacher confirms & completes past trial -> trial_completed (linked to student & visitor_id)
        booking = Booking.objects.get(pk=booking_id)
        past_start = timezone.now() - timedelta(hours=2)
        Booking.objects.filter(pk=booking.pk).update(
            status=Booking.Status.CONFIRMED,
            start_at=past_start,
            end_at=past_start + timedelta(minutes=25),
        )
        complete_res = self.teacher_client.post(
            reverse("booking:complete_lesson", kwargs={"booking_id": booking.pk}),
            {"note": "Great trial!"},
        )
        self.assertEqual(complete_res.status_code, 200)

        trial_ev = FunnelEvent.objects.get(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.TRIAL_COMPLETED,
            user=new_student,
        )
        self.assertEqual(trial_ev.visitor_id, visitor_id)
        self.assertEqual(trial_ev.metadata.get("booking_id"), booking.pk)

        # 6. Student initiates checkout order -> order_initiated (and reused WALLET_TOPUP does not duplicate)
        init_res = self.anon_client.post(
            reverse("wallet:student_topup_initiate"),
            {
                "order_purpose": Order.Purpose.PACKAGE_CHECKOUT,
                "target_offer_id": str(self.offer.id),
            },
        )
        self.assertEqual(init_res.status_code, 200)
        order_id = init_res.json()["order_id"]

        order_ev = FunnelEvent.objects.get(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.ORDER_INITIATED,
            user=new_student,
        )
        self.assertEqual(order_ev.visitor_id, visitor_id)
        self.assertEqual(order_ev.metadata.get("order_id"), order_id)
        self.assertEqual(
            order_ev.metadata.get("order_purpose"),
            Order.Purpose.PACKAGE_CHECKOUT,
        )

        # Reusing an existing WALLET_TOPUP order must only emit once
        order = Order.objects.get(pk=order_id)
        order.status = Order.Status.CANCELLED
        order.save(update_fields=["status"])
        w1 = create_topup_order(
            tenant=self.tenant,
            student=new_student,
            amount=Decimal("25.00"),
            visitor_id=visitor_id,
        )
        w2 = create_topup_order(
            tenant=self.tenant,
            student=new_student,
            amount=Decimal("25.00"),
            visitor_id=visitor_id,
        )
        self.assertEqual(w1.id, w2.id)
        self.assertEqual(
            FunnelEvent.objects.filter(
                tenant=self.tenant,
                event_name=FunnelEvent.EventName.ORDER_INITIATED,
                user=new_student,
            ).count(),
            2,
        )

        # 7. Payment completes (background / manual top-up) -> payment_completed (idempotent)
        payment = process_manual_topup(
            tenant=self.tenant,
            student=new_student,
            amount=Decimal("25.00"),
            reference_id="manual-ref-funnel-001",
            admin_user=self.teacher_user,
        )
        mark_payment_successful(payment=payment)  # idempotent call

        payment_events = FunnelEvent.objects.filter(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.PAYMENT_COMPLETED,
            user=new_student,
        )
        self.assertEqual(payment_events.count(), 1)
        self.assertEqual(payment_events.first().visitor_id, visitor_id)
        self.assertEqual(payment_events.first().metadata.get("payment_id"), payment.id)

    def test_auto_complete_and_dispute_teacher_favor_emit_trial_completed_for_trial_only(
        self,
    ):
        from portfolio.models import FunnelEvent

        # Seed a visitor signup for student_user
        visitor_id = uuid.uuid4()
        FunnelEvent.objects.create(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.SIGNUP_COMPLETED,
            visitor_id=visitor_id,
            user=self.student_user,
        )

        # Auto-complete path on a paid (RESERVED) trial booking
        self.teacher.trial_price = Decimal("10.00")
        self.teacher.save(update_fields=["trial_price"])
        process_manual_topup(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("20.00"),
            reference_id="manual-ref-paid-trial-1",
            admin_user=self.teacher_user,
        )
        trial_start = datetime.combine(
            self.future_day, dt_time(11, 0), tzinfo=ZoneInfo("UTC")
        )
        trial_booking = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student_user,
            start_at=trial_start,
            lesson_option="trial",
        )
        past_end = timezone.now() - timedelta(hours=50)
        Booking.objects.filter(pk=trial_booking.pk).update(
            status=Booking.Status.CONFIRMED,
            start_at=past_end - timedelta(minutes=25),
            end_at=past_end,
        )
        auto_complete_lessons_task()

        self.assertEqual(
            FunnelEvent.objects.filter(
                tenant=self.tenant,
                event_name=FunnelEvent.EventName.TRIAL_COMPLETED,
                user=self.student_user,
                visitor_id=visitor_id,
            ).count(),
            1,
        )

        # Dispute resolved in teacher favor on a second trial (e.g. another user)
        other_student = User.objects.create_user(
            username="funnel_dispute_student",
            email="funnel_dispute@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        other_visitor = uuid.uuid4()
        FunnelEvent.objects.create(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.SIGNUP_COMPLETED,
            visitor_id=other_visitor,
            user=other_student,
        )
        process_manual_topup(
            tenant=self.tenant,
            student=other_student,
            amount=Decimal("20.00"),
            reference_id="manual-ref-paid-trial-other-1",
            admin_user=self.teacher_user,
        )
        dispute_start = datetime.combine(
            self.future_day, dt_time(12, 0), tzinfo=ZoneInfo("UTC")
        )
        disputed_trial = create_booking_with_hold(
            teacher=self.teacher,
            student=other_student,
            start_at=dispute_start,
            lesson_option="trial",
        )
        Booking.objects.filter(pk=disputed_trial.pk).update(
            status=Booking.Status.DISPUTING,
            dispute_opened_at=timezone.now() - timedelta(hours=2),
            start_at=timezone.now() - timedelta(hours=4),
            end_at=timezone.now() - timedelta(hours=3),
        )
        disputed_trial.refresh_from_db()
        resolve_dispute(
            tenant=self.tenant,
            booking=disputed_trial,
            teacher_user=self.teacher_user,
            resolution=Booking.DisputeResolution.TEACHER_FAVOR,
        )

        self.assertEqual(
            FunnelEvent.objects.filter(
                tenant=self.tenant,
                event_name=FunnelEvent.EventName.TRIAL_COMPLETED,
                user=other_student,
                visitor_id=other_visitor,
            ).count(),
            1,
        )

        # Regular lesson completion must NOT emit trial_completed
        reg_start = datetime.combine(
            self.future_day, dt_time(14, 0), tzinfo=ZoneInfo("UTC")
        )
        process_manual_topup(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("50.00"),
            reference_id="manual-ref-regular-1",
            admin_user=self.teacher_user,
        )
        regular_booking = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student_user,
            start_at=reg_start,
            lesson_option="regular_50",
        )
        Booking.objects.filter(pk=regular_booking.pk).update(
            status=Booking.Status.CONFIRMED,
            start_at=past_end - timedelta(minutes=50),
            end_at=past_end,
        )
        auto_complete_lessons_task()
        self.assertEqual(
            FunnelEvent.objects.filter(
                tenant=self.tenant,
                event_name=FunnelEvent.EventName.TRIAL_COMPLETED,
                user=self.student_user,
            ).count(),
            1,
        )

    def test_cross_device_mismatched_cookie_still_preserves_signup_visitor_id(self):
        from portfolio.models import FunnelEvent

        home_res = self.anon_client.get(reverse("portfolio:landing_page"))
        desktop_visitor = uuid.UUID(home_res.cookies["visitor_id"].value)

        with self.captureOnCommitCallbacks(execute=True):
            signup_res = self.anon_client.post(
                reverse("accounts:student_signup"),
                {
                    "first_name": "Ken",
                    "last_name": "Wu",
                    "email": "ken.cross@example.com",
                    "password1": "StrongPass#2026!",
                    "timezone": "Asia/Taipei",
                },
                REMOTE_ADDR="203.0.113.45",
            )
        self.assertEqual(signup_res.status_code, 302)
        student = User.objects.get(email="ken.cross@example.com")

        # Separate phone browser hits /login/ first and receives its own V2 cookie
        phone_client = self.client_class()
        login_get = phone_client.get(reverse("accounts:login"))
        phone_visitor = uuid.UUID(login_get.cookies["visitor_id"].value)
        self.assertNotEqual(phone_visitor, desktop_visitor)

        # Verifying email on the phone links to desktop_visitor and syncs the phone cookie
        token = email_verification_token_generator.make_token(student)
        verify_res = phone_client.post(
            reverse("accounts:verify_email", kwargs={"token": token})
        )
        self.assertEqual(verify_res.status_code, 302)
        self.assertEqual(
            uuid.UUID(verify_res.cookies["visitor_id"].value),
            desktop_visitor,
        )

        # Even if another browser with a different V3 cookie books/initiates order, user's signup visitor_id wins
        third_client = self.client_class()
        third_client.force_login(student)
        third_home = third_client.get(reverse("portfolio:landing_page"))
        self.assertNotEqual(
            uuid.UUID(third_home.cookies["visitor_id"].value),
            desktop_visitor,
        )
        TermsAcceptance.objects.create(
            tenant=self.tenant,
            user=student,
            version="2026.2",
            ip_address="203.0.113.46",
        )
        slot_start = datetime.combine(
            self.future_day, dt_time(13, 0), tzinfo=ZoneInfo("UTC")
        )
        with self.captureOnCommitCallbacks(execute=True):
            book_res = third_client.post(
                reverse("booking:book_slot"),
                {"start_at": slot_start.isoformat(), "lesson_option": "trial"},
                REMOTE_ADDR="203.0.113.46",
            )
        self.assertEqual(book_res.status_code, 200)

        init_res = third_client.post(
            reverse("wallet:student_topup_initiate"),
            {
                "order_purpose": Order.Purpose.PACKAGE_CHECKOUT,
                "target_offer_id": str(self.offer.id),
            },
        )
        self.assertEqual(init_res.status_code, 200)

        user_events = FunnelEvent.objects.filter(tenant=self.tenant, user=student)
        self.assertEqual(
            set(user_events.values_list("visitor_id", flat=True)),
            {desktop_visitor},
        )

    def test_funnel_event_failure_inside_atomic_block_does_not_poison_booking(self):
        from django.db import transaction

        slot_start = datetime.combine(
            self.future_day, dt_time(15, 0), tzinfo=ZoneInfo("UTC")
        )
        # Real PostgreSQL VARCHAR(64) DataError inside safe_record_backend_funnel_event
        # must roll back only the inner savepoint and keep the outer booking transaction intact.
        with patch(
            "portfolio.analytics.resolve_attribution_for_visitor",
            return_value=("x" * 100, ""),
        ):
            with transaction.atomic():
                booking = create_booking_with_hold(
                    teacher=self.teacher,
                    student=self.student_user,
                    start_at=slot_start,
                    lesson_option="trial",
                )
                self.assertTrue(Booking.objects.filter(pk=booking.pk).exists())

        self.assertIsNotNone(booking.pk)
        self.assertTrue(Booking.objects.filter(pk=booking.pk).exists())


class TeacherAnalyticsViewTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)

    def test_teacher_dashboard_omits_funnel_and_sidebar_places_analytics_below_finance(
        self,
    ):
        res = self.teacher_client.get(reverse("booking:teacher_dashboard"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode("utf-8")

        self.assertIn("Upcoming Lessons", html)
        self.assertIn("Past Lessons", html)
        self.assertNotIn("conversionFunnelSection", html)
        self.assertNotIn("Student Journey", html)
        self.assertNotIn("180-day retention", html)

        analytics_url = reverse("portfolio:teacher_analytics")
        finance_url = reverse("payments:teacher_finance")
        settings_url = reverse("portfolio:teacher_settings_account")
        self.assertIn(f'href="{analytics_url}"', html)
        self.assertLess(html.index(finance_url), html.index(analytics_url))
        self.assertLess(html.index(analytics_url), html.index(settings_url))

        # Landing page teacher dropdown and mobile offcanvas also include Analytics
        landing_res = self.teacher_client.get(reverse("portfolio:landing_page"))
        self.assertEqual(landing_res.status_code, 200)
        self.assertEqual(
            landing_res.content.decode("utf-8").count(f'href="{analytics_url}"'),
            2,
        )

    def test_teacher_analytics_access_control(self):
        url = reverse("portfolio:teacher_analytics")
        self.assertEqual(self.anon_client.get(url).status_code, 302)
        self.assertEqual(self.student_client.get(url).status_code, 403)

    def test_teacher_analytics_renders_7_friendly_steps_7d_30d_all_time_and_hides_tech_steps(
        self,
    ):
        from django.contrib import admin

        from portfolio.models import FunnelEvent

        now = timezone.now()
        v1 = uuid.uuid4()
        v2 = uuid.uuid4()
        v3 = uuid.uuid4()
        v4 = uuid.uuid4()

        # Within 7 days: 2 landing_view visitors -> 1 availability_preview_view (50%),
        # 1 visitor clicking slots twice (distinct=1, 100%), 1 guest inquiry
        FunnelEvent.objects.create(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.LANDING_VIEW,
            visitor_id=v1,
            created_at=now - timedelta(days=2),
        )
        FunnelEvent.objects.create(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.LANDING_VIEW,
            visitor_id=v2,
            created_at=now - timedelta(days=1),
        )
        FunnelEvent.objects.create(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.AVAILABILITY_PREVIEW_VIEW,
            visitor_id=v1,
            created_at=now - timedelta(days=1),
        )
        FunnelEvent.objects.create(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.SLOT_CLICKED,
            visitor_id=v1,
            created_at=now - timedelta(days=1),
        )
        FunnelEvent.objects.create(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.SLOT_CLICKED,
            visitor_id=v1,
            created_at=now - timedelta(hours=12),
        )
        FunnelEvent.objects.create(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.GUEST_INQUIRY_SENT,
            visitor_id=v2,
            created_at=now - timedelta(days=1),
        )

        # Within 30 days (15 days ago): v3 completed all 9 backend events including
        # email_verified and order_initiated (still persisted, hidden from teacher UI)
        for ev_name in (
            FunnelEvent.EventName.LANDING_VIEW,
            FunnelEvent.EventName.AVAILABILITY_PREVIEW_VIEW,
            FunnelEvent.EventName.SLOT_CLICKED,
            FunnelEvent.EventName.SIGNUP_COMPLETED,
            FunnelEvent.EventName.EMAIL_VERIFIED,
            FunnelEvent.EventName.BOOKING_REQUESTED,
            FunnelEvent.EventName.TRIAL_COMPLETED,
            FunnelEvent.EventName.ORDER_INITIATED,
        ):
            FunnelEvent.objects.create(
                tenant=self.tenant,
                event_name=ev_name,
                visitor_id=v3,
                user=(
                    self.student_user
                    if "landing" not in ev_name and "availability" not in ev_name
                    else None
                ),
                created_at=now - timedelta(days=15),
            )

        # Older than 30 days (60 days ago): v4 landed + legacy null-visitor payment_completed
        FunnelEvent.objects.create(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.LANDING_VIEW,
            visitor_id=v4,
            created_at=now - timedelta(days=60),
        )
        FunnelEvent.objects.create(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.PAYMENT_COMPLETED,
            visitor_id=None,
            user=self.student_user,
            created_at=now - timedelta(days=60),
        )

        analytics_url = reverse("portfolio:teacher_analytics")
        res = self.teacher_client.get(analytics_url)
        self.assertEqual(res.status_code, 200)
        html = res.content.decode("utf-8")

        self.assertRegex(
            html,
            rf'<a[^>]*href="{analytics_url}"[^>]*class="sidebar-link[^"]*active"',
        )
        self.assertContains(res, '<h1 class="page-title mb-1">Analytics</h1>')
        self.assertContains(res, "Student Journey")
        self.assertContains(res, "Visitors &rarr; Paid Students")
        self.assertContains(res, "Guest Inquiries")
        self.assertContains(res, "Last 7d")
        self.assertContains(res, "Last 30d")
        self.assertContains(res, "All-Time")
        self.assertNotContains(res, "180-day retention")
        self.assertNotContains(res, "Email Verified")
        self.assertNotContains(res, "Orders Initiated")
        self.assertNotContains(res, 'data-funnel-step="email_verified"')
        self.assertNotContains(res, 'data-funnel-step="order_initiated"')

        expected_labels = [
            "Visited your page",
            "Viewed your schedule",
            "Selected a time slot",
            "Created an account",
            "Booked a lesson",
            "Completed a trial",
            "Bought a package",
        ]
        for label in expected_labels:
            self.assertContains(res, label)

        funnel = res.context["conversion_funnel"]
        windows = {w["key"]: w for w in funnel["windows"]}
        self.assertEqual(set(windows.keys()), {"7d", "30d", "all"})

        # 7d: 7 visible steps only
        self.assertEqual(len(windows["7d"]["steps"]), 7)
        steps_7d = {s["key"]: s for s in windows["7d"]["steps"]}
        self.assertEqual(steps_7d["landing_view"]["count"], 2)
        self.assertEqual(steps_7d["landing_view"]["rate_display"], "—")
        self.assertEqual(steps_7d["availability_preview_view"]["count"], 1)
        self.assertEqual(steps_7d["availability_preview_view"]["rate_display"], "50%")
        self.assertEqual(steps_7d["slot_clicked"]["count"], 1)
        self.assertEqual(steps_7d["slot_clicked"]["rate_display"], "100%")
        self.assertEqual(steps_7d["signup_completed"]["count"], 0)
        self.assertEqual(steps_7d["signup_completed"]["rate_display"], "0%")
        self.assertEqual(steps_7d["booking_requested"]["count"], 0)
        self.assertEqual(steps_7d["booking_requested"]["rate_display"], "—")
        self.assertEqual(windows["7d"]["guest_inquiries_count"], 1)

        # 30d: booked_lesson steps directly from created_account (skipping email_verified)
        steps_30d = {s["key"]: s for s in windows["30d"]["steps"]}
        self.assertEqual(steps_30d["landing_view"]["count"], 3)
        self.assertEqual(steps_30d["availability_preview_view"]["count"], 2)
        self.assertEqual(
            steps_30d["availability_preview_view"]["rate_display"], "66.7%"
        )
        self.assertEqual(steps_30d["signup_completed"]["count"], 1)
        self.assertEqual(steps_30d["booking_requested"]["count"], 1)
        self.assertEqual(steps_30d["booking_requested"]["rate_display"], "100%")
        self.assertEqual(steps_30d["trial_completed"]["count"], 1)
        self.assertEqual(steps_30d["trial_completed"]["rate_display"], "100%")

        # All-Time: payment_completed steps directly from trial_completed (skipping order_initiated)
        steps_all = {s["key"]: s for s in windows["all"]["steps"]}
        self.assertEqual(steps_all["landing_view"]["count"], 4)
        self.assertEqual(steps_all["trial_completed"]["count"], 1)
        self.assertEqual(steps_all["payment_completed"]["count"], 1)
        self.assertEqual(steps_all["payment_completed"]["rate_display"], "100%")
        self.assertEqual(windows["all"]["overall_rate_display"], "25%")

        # Backend still stores diagnostic events & Django Admin exposes all events read-only
        self.assertTrue(
            FunnelEvent.objects.filter(
                tenant=self.tenant,
                event_name=FunnelEvent.EventName.EMAIL_VERIFIED,
            ).exists()
        )
        self.assertTrue(
            FunnelEvent.objects.filter(
                tenant=self.tenant,
                event_name=FunnelEvent.EventName.ORDER_INITIATED,
            ).exists()
        )
        self.assertIn(FunnelEvent, admin.site._registry)
        fe_admin = admin.site._registry[FunnelEvent]
        self.assertEqual(fe_admin.date_hierarchy, "created_at")
        self.assertEqual(
            tuple(fe_admin.list_filter),
            ("event_name", "created_at", "utm_source", "referrer_domain"),
        )
        self.assertFalse(fe_admin.has_add_permission(res.wsgi_request))
        self.assertFalse(fe_admin.has_change_permission(res.wsgi_request))

    def test_teacher_analytics_renders_zero_state_safely(self):
        res = self.teacher_client.get(reverse("portfolio:teacher_analytics"))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Student Journey")
        funnel = res.context["conversion_funnel"]
        for window in funnel["windows"]:
            self.assertEqual(window["guest_inquiries_count"], 0)
            self.assertEqual(window["overall_rate_display"], "—")


class FunnelRetentionTaskTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.tenant = Tenant.objects.get(
            teacher_profile=cls.teacher_user.teacher_profile
        )

    def test_prune_old_funnel_events_deletes_rows_older_than_180_days_and_preserves_recent(
        self,
    ):
        from portfolio.models import FunnelEvent
        from portfolio.tasks import prune_old_funnel_events_task

        now = timezone.now()
        old_ev = FunnelEvent.objects.create(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.LANDING_VIEW,
            visitor_id=uuid.uuid4(),
            created_at=now - timedelta(days=181),
        )
        boundary_ev = FunnelEvent.objects.create(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.LANDING_VIEW,
            visitor_id=uuid.uuid4(),
            created_at=now - timedelta(days=180),
        )
        recent_ev = FunnelEvent.objects.create(
            tenant=self.tenant,
            event_name=FunnelEvent.EventName.PAYMENT_COMPLETED,
            visitor_id=uuid.uuid4(),
            user=self.student_user,
            created_at=now - timedelta(days=10),
        )

        deleted_count = prune_old_funnel_events_task(now=now)
        self.assertEqual(deleted_count, 1)
        self.assertFalse(FunnelEvent.objects.filter(pk=old_ev.pk).exists())
        self.assertTrue(FunnelEvent.objects.filter(pk=boundary_ev.pk).exists())
        self.assertTrue(FunnelEvent.objects.filter(pk=recent_ev.pk).exists())

        schedule = settings.CELERY_BEAT_SCHEDULE
        self.assertIn("prune-old-funnel-events-daily", schedule)
        self.assertEqual(
            schedule["prune-old-funnel-events-daily"]["task"],
            "portfolio.tasks.prune_old_funnel_events_task",
        )

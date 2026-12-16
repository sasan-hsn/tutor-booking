from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from accounts.models import Tenant, TermsAcceptance
from accounts.tests.base import RoleTestCase
from packages.models import PackageOffer, StudentPackage
from wallet.services import credit_wallet, get_or_create_wallet

User = get_user_model()


class StudentPackageCheckoutAndMyPackagesViewTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)

    def setUp(self):
        super().setUp()
        self.teacher.lesson_price = Decimal("20.00")
        self.teacher.lesson_price_25 = Decimal("12.00")
        self.teacher.offers_trial = True
        self.teacher.trial_price = Decimal("10.00")
        self.teacher.save()
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])

        self.other_student = User.objects.create_user(
            username="other_pkg_view_student",
            email="other_pkg_view@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        self.standard_50 = PackageOffer.objects.get(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=50,
            lesson_count=5,
        )  # 5 * 19.00 = 95.00

    def _accept_current_terms(self, user=None):
        TermsAcceptance.objects.get_or_create(
            user=user or self.student_user,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            defaults={"ip_address": "127.0.0.1", "user_agent": "TestAgent"},
        )

    def _seed_balance(self, amount: Decimal, user=None, ref="seed-1"):
        wallet = get_or_create_wallet(
            tenant=self.tenant,
            user=user or self.student_user,
            currency="USD",
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=amount,
            idempotency_key=f"test-seed:{(user or self.student_user).id}:{ref}",
            reference_id=ref,
            description="Test seed funds",
        )
        return wallet

    def test_offer_checkout_preview_returns_404_for_unauthorized_private_or_inactive(
        self,
    ):
        private_offer = PackageOffer.objects.create(
            tenant=self.tenant,
            teacher=self.teacher,
            title="Private 4-Pack",
            offer_kind=PackageOffer.OfferKind.CUSTOM,
            duration_minutes=50,
            lesson_count=4,
            pricing_mode=PackageOffer.PricingMode.DISCOUNT_PERCENT,
            discount_percent=Decimal("10.00"),
            validity_days=60,
            visibility=PackageOffer.Visibility.PRIVATE,
            is_active=True,
        )
        private_offer.eligible_students.add(self.student_user)

        self.client.force_login(self.other_student)
        unauth_res = self.client.get(
            reverse(
                "packages:offer_checkout_preview",
                kwargs={"offer_id": private_offer.id},
            )
        )
        self.assertEqual(unauth_res.status_code, 404)

        auth_res = self.student_client.get(
            reverse(
                "packages:offer_checkout_preview",
                kwargs={"offer_id": private_offer.id},
            )
        )
        self.assertEqual(auth_res.status_code, 200)

        private_offer.is_active = False
        private_offer.save(update_fields=["is_active"])
        inactive_res = self.student_client.get(
            reverse(
                "packages:offer_checkout_preview",
                kwargs={"offer_id": private_offer.id},
            )
        )
        self.assertEqual(inactive_res.status_code, 404)

    def test_offer_checkout_preview_computes_shortfall_dust_floor_and_quick_fill_20(
        self,
    ):
        # Balance $94.50 vs $95.00 -> $0.50 shortfall -> floored to $1.00, quick_fill_20 eligible
        self._seed_balance(Decimal("94.50"), ref="dust-floor")
        res = self.student_client.get(
            reverse(
                "packages:offer_checkout_preview",
                kwargs={"offer_id": self.standard_50.id},
            )
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["total_price"], "95.00")
        self.assertEqual(data["available_balance"], "94.50")
        self.assertEqual(data["shortfall"], "0.50")
        self.assertEqual(data["order_amount"], "1.00")
        self.assertTrue(data["is_dust_floored"])
        self.assertTrue(data["offer_quick_fill_20"])
        self.assertFalse(data["wallet_covers_full"])

    def test_single_lesson_checkout_preview_enforces_paid_trial_eligibility(self):
        res = self.student_client.get(
            reverse(
                "packages:single_lesson_checkout_preview",
                kwargs={"lesson_option": "trial"},
            )
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["lesson_option"], "trial")
        self.assertEqual(data["total_price"], "10.00")
        self.assertEqual(data["order_amount"], "10.00")
        self.assertFalse(data["offer_quick_fill_20"])

        self.teacher.trial_price = None
        self.teacher.save()
        free_res = self.student_client.get(
            reverse(
                "packages:single_lesson_checkout_preview",
                kwargs={"lesson_option": "trial"},
            )
        )
        self.assertEqual(free_res.status_code, 400)

    def test_wallet_purchase_endpoint_requires_terms_2026_2_and_mints_package(self):
        self._seed_balance(Decimal("100.00"), ref="wallet-buy")
        url = reverse(
            "packages:purchase_from_wallet",
            kwargs={"offer_id": self.standard_50.id},
        )

        # Prior 2026.1 acceptance must be blocked under 2026.2
        TermsAcceptance.objects.create(
            user=self.student_user,
            tenant=self.tenant,
            version="2026.1",
            ip_address="127.0.0.1",
            user_agent="OldAgent",
        )
        blocked_res = self.student_client.post(
            url, HTTP_X_REQUESTED_WITH="XMLHttpRequest"
        )
        self.assertEqual(blocked_res.status_code, 403)
        self.assertEqual(blocked_res.json()["error"], "terms_not_accepted")
        self.assertEqual(StudentPackage.objects.count(), 0)

        # Accepting 2026.2 allows 1-click wallet purchase
        self._accept_current_terms()
        ok_res = self.student_client.post(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(ok_res.status_code, 200)
        payload = ok_res.json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["available_balance"], "5.00")
        self.assertEqual(payload["package_balance"], "95.00")
        self.assertEqual(StudentPackage.objects.count(), 1)

    def test_student_my_packages_view_and_cancellation_preview_and_cancel_guards(self):
        from packages.services import purchase_package_from_wallet

        self._accept_current_terms()
        self._seed_balance(Decimal("100.00"), ref="my-pkg-cancel")
        pkg = purchase_package_from_wallet(
            tenant=self.tenant,
            student=self.student_user,
            offer_id=self.standard_50.id,
        )

        # My Packages page renders package with progress and Book Lesson CTA
        page_res = self.student_client.get(reverse("packages:student_packages"))
        self.assertEqual(page_res.status_code, 200)
        self.assertContains(page_res, pkg.title)
        self.assertContains(page_res, "5 / 5")

        # Other student receives 404 on clawback preview and cancel
        self.client.force_login(self.other_student)
        self._accept_current_terms(self.other_student)
        other_prev = self.client.get(
            reverse(
                "packages:student_package_clawback_preview",
                kwargs={"package_id": pkg.id},
            )
        )
        self.assertEqual(other_prev.status_code, 404)
        other_cancel = self.client.post(
            reverse("packages:student_package_cancel", kwargs={"package_id": pkg.id})
        )
        self.assertEqual(other_cancel.status_code, 404)

        # Simulate 5 used credits -> $0.00 refund -> blocked in preview & cancel
        pkg.used_credits = 5
        pkg.recognized_amount = Decimal("95.00")
        pkg.save(update_fields=["used_credits", "recognized_amount"])
        # Keep 4 used credits so status is ACTIVE but 4 * 20 = 80, refund = 15; wait 5 used = 0 remaining;
        # For $0 refund while ACTIVE with 1 credit left: use 4 used on a 5-pack where regular=25 and total_paid=95 -> 4*25=100 >= 95
        pkg.used_credits = 4
        pkg.recognized_amount = Decimal("76.00")
        pkg.regular_unit_price_snapshot = Decimal("25.00")
        pkg.save(
            update_fields=[
                "used_credits",
                "recognized_amount",
                "regular_unit_price_snapshot",
            ]
        )
        zero_prev = self.student_client.get(
            reverse(
                "packages:student_package_clawback_preview",
                kwargs={"package_id": pkg.id},
            )
        )
        self.assertEqual(zero_prev.status_code, 200)
        self.assertFalse(zero_prev.json()["can_cancel"])
        self.assertEqual(zero_prev.json()["refund_amount"], "0.00")

        zero_cancel = self.student_client.post(
            reverse("packages:student_package_cancel", kwargs={"package_id": pkg.id})
        )
        self.assertEqual(zero_cancel.status_code, 400)

        # Reset to 1 used credit at $20.00 regular -> total_paid 95 - 20 = 75.00 refund, clawback 1.00
        pkg.used_credits = 1
        pkg.recognized_amount = Decimal("19.00")
        pkg.regular_unit_price_snapshot = Decimal("20.00")
        pkg.save(
            update_fields=[
                "used_credits",
                "recognized_amount",
                "regular_unit_price_snapshot",
            ]
        )
        ok_prev = self.student_client.get(
            reverse(
                "packages:student_package_clawback_preview",
                kwargs={"package_id": pkg.id},
            )
        )
        self.assertEqual(ok_prev.status_code, 200)
        self.assertTrue(ok_prev.json()["can_cancel"])
        self.assertEqual(ok_prev.json()["refund_amount"], "75.00")
        self.assertEqual(ok_prev.json()["discount_adjustment"], "1.00")

        # Cancellation succeeds even if Terms were not re-accepted (cancelling owned packages is unrestricted)
        TermsAcceptance.objects.filter(user=self.student_user).delete()
        ok_cancel = self.student_client.post(
            reverse("packages:student_package_cancel", kwargs={"package_id": pkg.id})
        )
        self.assertEqual(ok_cancel.status_code, 200)
        self.assertEqual(ok_cancel.json()["refund_amount"], "75.00")
        self.assertEqual(
            ok_cancel.json()["status"], StudentPackage.Status.CANCELLED_REFUNDED
        )


class PackageBookingSelectorWalletAttributionAndRosterTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)

    def setUp(self):
        super().setUp()
        self.teacher.lesson_price = Decimal("20.00")
        self.teacher.lesson_price_25 = Decimal("12.00")
        self.teacher.offers_trial = False
        self.teacher.save()
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])
        TermsAcceptance.objects.get_or_create(
            user=self.student_user,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            defaults={"ip_address": "127.0.0.1", "user_agent": "TestAgent"},
        )
        self.offer_50 = PackageOffer.objects.get(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=50,
            lesson_count=5,
        )

    def _seed_balance(self, amount: Decimal, ref="s4"):
        wallet = get_or_create_wallet(
            tenant=self.tenant,
            user=self.student_user,
            currency="USD",
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=amount,
            idempotency_key=f"test-s4:{self.student_user.id}:{ref}",
            reference_id=ref,
            description="Test seed",
        )
        return wallet

    def test_student_booking_hides_source_selector_without_packages_and_shows_fefo_default_with_packages(
        self,
    ):
        from packages.services import purchase_package_from_wallet

        # First-time / cash student with 0 packages sees NO payment source banner above calendar
        empty_res = self.student_client.get(reverse("booking:student_booking"))
        self.assertEqual(empty_res.status_code, 200)
        self.assertNotContains(empty_res, 'id="bookingPaymentSourceWrapper"')
        self.assertNotContains(empty_res, 'id="bookingSinglePackageSummary"')

        # With 1 matching package and $0.00 wallet: calendar remains clean; bookingPaymentSourcesData carries the single FEFO package for #confirmBookingModal
        self._seed_balance(Decimal("95.00"), ref="single-pkg")
        single_pkg = purchase_package_from_wallet(
            tenant=self.tenant, student=self.student_user, offer_id=self.offer_50.id
        )
        single_res = self.student_client.get(reverse("booking:student_booking"))
        self.assertEqual(single_res.status_code, 200)
        single_html = single_res.content.decode()
        self.assertNotContains(single_res, 'id="bookingSinglePackageSummary"')
        self.assertIn('id="modalFundingSourceRow"', single_html)
        self.assertIn(single_pkg.title, single_html)

        # Purchase 2nd package; earlier expiry must be first FEFO option in bookingPaymentSourcesData
        self._seed_balance(Decimal("155.00"), ref="two-pkgs")
        pkg_sooner = single_pkg
        pkg_later = purchase_package_from_wallet(
            tenant=self.tenant, student=self.student_user, offer_id=self.offer_50.id
        )
        now = timezone.now()
        pkg_sooner.expires_at = now + timedelta(days=10)
        pkg_sooner.save(update_fields=["expires_at"])
        pkg_later.expires_at = now + timedelta(days=60)
        pkg_later.save(update_fields=["expires_at"])

        with_pkgs_res = self.student_client.get(reverse("booking:student_booking"))
        self.assertEqual(with_pkgs_res.status_code, 200)
        html = with_pkgs_res.content.decode()
        self.assertIn('id="bookingPaymentSourceSelector"', html)
        self.assertIn("5 credits left", html)
        sources_ctx = with_pkgs_res.context["booking_sources_data"]
        ids_50 = [p["id"] for p in sources_ctx["packages_by_duration"]["50"]]
        self.assertEqual(ids_50, [pkg_sooner.id, pkg_later.id])
        self.assertTrue(sources_ctx["wallet_covers_50"])

    def test_student_wallet_renders_package_balance_kpi_link_and_package_filter(self):
        from packages.services import purchase_package_from_wallet

        self._seed_balance(Decimal("120.00"), ref="wallet-kpi")
        purchase_package_from_wallet(
            tenant=self.tenant, student=self.student_user, offer_id=self.offer_50.id
        )

        res = self.student_client.get(reverse("wallet:student_wallet"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()
        self.assertIn('id="walletPackageBalanceValue"', html)
        self.assertIn("$95.00", html)
        self.assertIn(reverse("packages:student_packages"), html)
        self.assertIn("?type=PACKAGE", html)

        filtered = self.student_client.get(
            f"{reverse('wallet:student_wallet')}?type=PACKAGE"
        )
        self.assertEqual(filtered.status_code, 200)
        self.assertContains(filtered, "Lesson Package Purchase")

    def test_lesson_detail_modal_and_chat_booking_anchor_include_package_attribution(
        self,
    ):
        from datetime import time
        from zoneinfo import ZoneInfo

        from booking.models import Booking, RegularAvailability
        from booking.services import create_booking_with_hold, resolve_lesson_option
        from chat.services import record_booking_event
        from packages.services import purchase_package_from_wallet

        self._seed_balance(Decimal("100.00"), ref="pkg-book")
        pkg = purchase_package_from_wallet(
            tenant=self.tenant, student=self.student_user, offer_id=self.offer_50.id
        )

        tz = ZoneInfo(self.teacher_user.timezone)
        target_day = timezone.localdate() + timedelta(days=2)
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=target_day.weekday(),
            start_time=time(9, 0),
            end_time=time(17, 0),
        )
        slot_start = timezone.datetime.combine(target_day, time(10, 0), tzinfo=tz)
        booking = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student_user,
            start_at=slot_start,
            lesson_option="regular_50",
            resolve_fn=resolve_lesson_option,
            student_package_id=pkg.id,
        )

        student_detail = self.student_client.get(
            reverse("booking:lesson_detail_student", kwargs={"booking_id": booking.id})
        )
        self.assertEqual(student_detail.status_code, 200)
        self.assertContains(
            student_detail,
            f"{pkg.title} · 50 min · $19.00 value",
        )

        teacher_detail = self.teacher_client.get(
            reverse("booking:lesson_detail", kwargs={"booking_id": booking.id})
        )
        self.assertEqual(teacher_detail.status_code, 200)
        self.assertContains(
            teacher_detail,
            f"{pkg.title} · 50 min · $19.00 value",
        )

        booking.status = Booking.Status.CONFIRMED
        booking.save(update_fields=["status"])
        teacher_dash = self.teacher_client.get(reverse("booking:teacher_dashboard"))
        self.assertEqual(teacher_dash.status_code, 200)
        self.assertContains(teacher_dash, f'id="booking-{booking.id}"')
        self.assertNotContains(teacher_dash, "badge-package-credit")
        self.assertNotContains(
            teacher_dash,
            f"{pkg.title} · 50 min · $19.00 value",
        )

        msg = record_booking_event(booking, "booking_requested")
        self.assertIsNotNone(msg)
        self.assertEqual(msg.metadata["funding_source"], "package")
        self.assertEqual(msg.metadata["student_package_id"], pkg.id)
        self.assertEqual(msg.metadata["package_title"], pkg.title)
        self.assertEqual(msg.metadata["held_amount"], "19.00")

    def test_teacher_student_management_roster_includes_package_only_students(self):
        from packages.services import purchase_package_from_wallet

        self._seed_balance(Decimal("100.00"), ref="roster-pkg")
        purchase_package_from_wallet(
            tenant=self.tenant, student=self.student_user, offer_id=self.offer_50.id
        )

        res = self.teacher_client.get(reverse("booking:student_management"))
        self.assertEqual(res.status_code, 200)
        self.assertContains(
            res, self.student_user.get_full_name() or self.student_user.username
        )
        self.assertContains(res, "5 / 5")


class TeacherPackagesDashboardAndManualTopUpUITests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)

    def setUp(self):
        super().setUp()
        self.teacher.lesson_price = Decimal("20.00")
        self.teacher.lesson_price_25 = Decimal("12.00")
        self.teacher.save()
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])
        self.standard_50 = PackageOffer.objects.get(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=50,
            lesson_count=5,
        )

    def test_teacher_packages_dashboard_enforces_teacher_role(self):
        url = reverse("packages:teacher_packages")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.assertEqual(self.student_client.get(url).status_code, 403)
        res = self.teacher_client.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, self.standard_50.title)

    def test_teacher_can_update_standard_offer_create_private_custom_offer_and_toggle_active(
        self,
    ):
        # Update STANDARD offer discount & validity
        prefix = f"std_{self.standard_50.id}"
        std_res = self.teacher_client.post(
            reverse(
                "packages:teacher_standard_offer_update",
                kwargs={"offer_id": self.standard_50.id},
            ),
            {
                f"{prefix}-title": "5-Lesson Core Pack (50 min)",
                f"{prefix}-discount_percent": "8.00",
                f"{prefix}-validity_days": "120",
                f"{prefix}-is_active": "on",
            },
        )
        self.assertEqual(std_res.status_code, 302)
        self.standard_50.refresh_from_db()
        self.assertEqual(self.standard_50.title, "5-Lesson Core Pack (50 min)")
        self.assertEqual(self.standard_50.discount_percent, Decimal("8.00"))
        self.assertEqual(self.standard_50.validity_days, 120)

        # Create PRIVATE CUSTOM offer with FIXED_PRICE
        create_res = self.teacher_client.post(
            reverse("packages:teacher_custom_offer_create"),
            {
                "title": "Private VIP 4-Pack",
                "description": "Custom plan",
                "duration_minutes": "50",
                "lesson_count": "4",
                "pricing_mode": PackageOffer.PricingMode.FIXED_PRICE,
                "fixed_total_price": "70.00",
                "validity_days": "60",
                "visibility": PackageOffer.Visibility.PRIVATE,
                "eligible_students": [str(self.student_user.id)],
                "is_active": "on",
            },
        )
        self.assertEqual(create_res.status_code, 302)
        created = PackageOffer.objects.get(title="Private VIP 4-Pack")
        self.assertEqual(created.visibility, PackageOffer.Visibility.PRIVATE)
        self.assertEqual(
            list(created.eligible_students.values_list("id", flat=True)),
            [self.student_user.id],
        )

        # Deactivate via toggle (never hard delete)
        toggle_res = self.teacher_client.post(
            reverse(
                "packages:teacher_offer_toggle_active",
                kwargs={"offer_id": created.id},
            ),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(toggle_res.status_code, 200)
        created.refresh_from_db()
        self.assertFalse(created.is_active)

    def test_teacher_can_extend_package_expiry_and_preview_clawback(self):
        from packages.models import StudentPackageExpiryLog
        from packages.services import purchase_package_from_wallet

        wallet = get_or_create_wallet(
            tenant=self.tenant, user=self.student_user, currency="USD"
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("100.00"),
            idempotency_key="teacher-ext-seed",
            reference_id="teacher-ext-seed",
            description="Seed",
        )
        pkg = purchase_package_from_wallet(
            tenant=self.tenant,
            student=self.student_user,
            offer_id=self.standard_50.id,
        )
        new_date = (pkg.expires_at + timedelta(days=30)).date().isoformat()

        # Missing reason rejected with 400
        bad_res = self.teacher_client.post(
            reverse(
                "packages:teacher_extend_package_expiry",
                kwargs={"package_id": pkg.id},
            ),
            {"new_expires_date": new_date, "reason": "   "},
        )
        self.assertEqual(bad_res.status_code, 400)

        # Valid extension logs audit trail
        ok_res = self.teacher_client.post(
            reverse(
                "packages:teacher_extend_package_expiry",
                kwargs={"package_id": pkg.id},
            ),
            {"new_expires_date": new_date, "reason": "Travel extension"},
        )
        self.assertEqual(ok_res.status_code, 200)
        self.assertEqual(StudentPackageExpiryLog.objects.filter(package=pkg).count(), 1)

        # Read-only clawback preview returns expected breakdown
        prev_res = self.teacher_client.get(
            reverse(
                "packages:teacher_package_clawback_preview",
                kwargs={"package_id": pkg.id},
            )
        )
        self.assertEqual(prev_res.status_code, 200)
        self.assertEqual(prev_res.json()["refund_amount"], "95.00")

    def test_teacher_finance_renders_manual_topup_target_offer_and_credits_sub_topup_amount(
        self,
    ):
        res = self.teacher_client.get(reverse("payments:teacher_finance"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()
        self.assertIn('id="manualTopupForm"', html)
        self.assertIn('id="manualTopupTargetOffer"', html)
        self.assertIn('id="manualTopupOfferData"', html)
        self.assertIn("$1.00", html)

        # Single-lesson verified amount below $20 min_topup_amount succeeds cleanly
        ajax_res = self.teacher_client.post(
            reverse("payments:manual_topup"),
            {
                "student": str(self.student_user.id),
                "amount": "15.00",
                "reference_id": "refresh-bal-check",
                "notes": "Direct lesson coordination",
                "idempotency_key": "00000000-0000-4000-8000-000000000123",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(ajax_res.status_code, 200)
        ajax_payload = ajax_res.json()
        self.assertTrue(ajax_payload["success"])
        self.assertIsNone(ajax_payload.get("student_package_id"))

        # Selecting target_offer activates package directly when combined balance covers offer
        wallet = get_or_create_wallet(
            tenant=self.tenant, user=self.student_user, currency="USD"
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("75.00"),
            idempotency_key="seed-ui-75",
            reference_id="seed-ui-75",
            description="Seed 75",
        )
        pkg_res = self.teacher_client.post(
            reverse("payments:manual_topup"),
            {
                "student": str(self.student_user.id),
                "target_offer": str(self.standard_50.id),
                "amount": "5.00",
                "reference_id": "pkg-shortfall-5",
                "notes": "Remainder for 5-pack",
                "idempotency_key": "00000000-0000-4000-8000-000000000124",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(pkg_res.status_code, 200)
        pkg_payload = pkg_res.json()
        self.assertTrue(pkg_payload["success"])
        self.assertIsNotNone(pkg_payload.get("student_package_id"))

    def test_eligible_students_picker_excludes_admin_and_uses_list_markup(self):
        from packages.forms import CustomPackageOfferForm
        from payments.forms import ManualTopUpForm

        admin_student = User.objects.create_user(
            username="admin_hidden",
            email="admin-hidden@example.com",
            password="pw",
            role=User.Role.STUDENT,
            is_staff=True,
            is_superuser=True,
        )
        form = CustomPackageOfferForm(tenant=self.tenant, teacher=self.teacher_user)
        eligible_ids = list(
            form.fields["eligible_students"].queryset.values_list("id", flat=True)
        )
        self.assertIn(self.student_user.id, eligible_ids)
        self.assertNotIn(admin_student.id, eligible_ids)

        topup_form = ManualTopUpForm(tenant=self.tenant)
        self.assertNotIn(
            admin_student.id,
            list(topup_form.fields["student"].queryset.values_list("id", flat=True)),
        )

        res = self.teacher_client.get(reverse("packages:teacher_packages"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()
        self.assertIn('<ul class="eligible-students-list"', html)
        self.assertIn(
            'class="form-check-input eligible-student-checkbox"',
            html,
        )
        self.assertNotIn(
            '<div id="id_eligible_students" class="form-check-input',
            html,
        )
        self.assertNotIn("@admin_hidden", html)

    def test_student_packages_sorts_deterministically_and_fixes_usage_pct_and_cancelled_card(
        self,
    ):
        now = timezone.now()
        common = dict(
            tenant=self.tenant,
            student=self.student_user,
            teacher=self.teacher,
            source_offer=self.standard_50,
            duration_minutes=50,
            total_paid=Decimal("95.00"),
            regular_unit_price_snapshot=Decimal("20.00"),
        )
        pkg_exhausted = StudentPackage.objects.create(
            **common,
            title="Exhausted Pack",
            total_credits=5,
            used_credits=5,
            reserved_credits=0,
            status=StudentPackage.Status.EXHAUSTED,
            purchased_at=now - timedelta(days=1),
        )
        pkg_expired = StudentPackage.objects.create(
            **common,
            title="Expired Pack",
            total_credits=5,
            used_credits=2,
            reserved_credits=0,
            status=StudentPackage.Status.EXPIRED,
            purchased_at=now - timedelta(days=2),
            expires_at=now - timedelta(days=1),
        )
        pkg_cancelled = StudentPackage.objects.create(
            **common,
            title="Cancelled Pack",
            total_credits=5,
            used_credits=1,
            reserved_credits=0,
            status=StudentPackage.Status.CANCELLED_REFUNDED,
            purchased_at=now - timedelta(days=3),
            cancelled_at=now - timedelta(hours=4),
            refunded_amount=Decimal("75.00"),
        )
        pkg_active = StudentPackage.objects.create(
            **common,
            title="Active Zero Available Pack",
            total_credits=5,
            used_credits=0,
            reserved_credits=5,
            status=StudentPackage.Status.ACTIVE,
            purchased_at=now - timedelta(days=4),
            expires_at=now + timedelta(days=30),
        )
        pkg_zero_total = StudentPackage.objects.create(
            **common,
            title="Zero Total Pack",
            total_credits=0,
            used_credits=0,
            reserved_credits=0,
            status=StudentPackage.Status.EXHAUSTED,
            purchased_at=now - timedelta(days=5),
        )

        res = self.student_client.get(reverse("packages:student_packages"))
        self.assertEqual(res.status_code, 200)
        items = res.context["package_items"]
        self.assertEqual(
            [i["package"].id for i in items],
            [
                pkg_active.id,
                pkg_cancelled.id,
                pkg_expired.id,
                pkg_zero_total.id,
                pkg_exhausted.id,
            ],
        )
        self.assertEqual(items[0]["usage_pct"], 0)
        self.assertEqual(items[3]["usage_pct"], 0)

        html = res.content.decode()
        self.assertNotIn("#rates", html)
        self.assertIn('id="browsePackagesModal"', html)
        self.assertIn('id="packageCheckoutModal"', html)
        self.assertIn('id="checkoutHeaderText"', html)
        self.assertIn('id="checkoutPartialBalanceNote"', html)
        self.assertIn('id="checkoutQuickFill20Text"', html)
        self.assertIn('id="topUpModal"', html)
        self.assertIn('id="termsAcceptanceModal"', html)

        # Cancelled card hides credits/progress/expiry and shows Cancelled on + Refunded
        cancelled_marker = f'data-student-package-card="{pkg_cancelled.id}"'
        expired_marker = f'data-student-package-card="{pkg_expired.id}"'
        cancelled_section = html[
            html.index(cancelled_marker) : html.index(expired_marker)
        ]
        self.assertIn("Cancelled on", cancelled_section)
        self.assertIn("Refunded to Available Balance:", cancelled_section)
        self.assertIn("$75.00", cancelled_section)
        self.assertNotIn("credits available", cancelled_section)
        self.assertNotIn('role="progressbar"', cancelled_section)
        self.assertNotIn("No expiration", cancelled_section)

    def test_student_packages_empty_state_renders_inline_offers_without_rates_redirect(
        self,
    ):
        res = self.student_client.get(reverse("packages:student_packages"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()
        self.assertNotIn("#rates", html)
        self.assertIn("storefront-checkout-btn", html)
        self.assertIn('id="browsePackagesModal"', html)

    def test_teacher_packages_tab1_renders_base_rates_save_tier_disabled_and_copy_offer_links(
        self,
    ):
        inactive_std = PackageOffer.objects.get(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=25,
            lesson_count=10,
        )
        inactive_std.is_active = False
        inactive_std.save(update_fields=["is_active"])
        active_custom = PackageOffer.objects.create(
            tenant=self.tenant,
            teacher=self.teacher,
            title="Active Custom Deal",
            offer_kind=PackageOffer.OfferKind.CUSTOM,
            duration_minutes=50,
            lesson_count=3,
            pricing_mode=PackageOffer.PricingMode.FIXED_PRICE,
            fixed_total_price=Decimal("55.00"),
            validity_days=60,
            visibility=PackageOffer.Visibility.PUBLIC,
            is_active=True,
        )
        inactive_custom = PackageOffer.objects.create(
            tenant=self.tenant,
            teacher=self.teacher,
            title="Inactive Custom Deal",
            offer_kind=PackageOffer.OfferKind.CUSTOM,
            duration_minutes=50,
            lesson_count=4,
            pricing_mode=PackageOffer.PricingMode.FIXED_PRICE,
            fixed_total_price=Decimal("70.00"),
            validity_days=60,
            visibility=PackageOffer.Visibility.PUBLIC,
            is_active=False,
        )

        res = self.teacher_client.get(reverse("packages:teacher_packages"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()

        # Base single-lesson rates helper note above Standard Tiers
        self.assertIn("$12.00 / 25m", html)
        self.assertIn("$20.00 / 50m", html)

        # Save Tier buttons start disabled until card inputs change
        self.assertIn(
            'class="btn btn-sm btn-primary btn-save-standard-tier" disabled', html
        )

        # Active offers have enabled Copy Offer Link pointing to /?buy_offer=<id>#rates
        self.assertIn(
            f'data-copy-offer-link="/?buy_offer={self.standard_50.id}#rates"', html
        )
        self.assertIn(
            f'data-copy-offer-link="/?buy_offer={active_custom.id}#rates"', html
        )
        self.assertIn("Copy Offer Link", html)

        # Inactive offers render Copy Offer Link disabled with tooltip
        self.assertRegex(
            html,
            rf'data-copy-offer-link="/\?buy_offer={inactive_std.id}#rates"\s+disabled',
        )
        self.assertRegex(
            html,
            rf'data-copy-offer-link="/\?buy_offer={inactive_custom.id}#rates"\s+disabled',
        )
        self.assertIn("Activate offer to copy link", html)

    def test_teacher_packages_tab2_renders_inline_credits_auto_filter_and_cancelled_row_rules(
        self,
    ):
        now = timezone.now()
        common = dict(
            tenant=self.tenant,
            student=self.student_user,
            teacher=self.teacher,
            source_offer=self.standard_50,
            duration_minutes=50,
            total_paid=Decimal("95.00"),
            regular_unit_price_snapshot=Decimal("20.00"),
        )
        pkg_active = StudentPackage.objects.create(
            **common,
            title="Active Pack Row",
            total_credits=5,
            used_credits=0,
            reserved_credits=1,
            status=StudentPackage.Status.ACTIVE,
            purchased_at=now - timedelta(days=1),
            expires_at=now + timedelta(days=30),
        )
        pkg_cancelled = StudentPackage.objects.create(
            **common,
            title="Cancelled Pack Row",
            total_credits=5,
            used_credits=1,
            reserved_credits=0,
            status=StudentPackage.Status.CANCELLED_REFUNDED,
            purchased_at=now - timedelta(days=3),
            cancelled_at=now - timedelta(hours=2),
            refunded_amount=Decimal("75.00"),
        )

        res = self.teacher_client.get(
            f"{reverse('packages:teacher_packages')}?tab=students"
        )
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()

        # Manual Filter submit button removed; Reset link retained
        form_start = html.index('id="studentPackagesFilterForm"')
        form_end = html.index("</form>", form_start)
        filter_form_html = html[form_start:form_end]
        self.assertNotIn('type="submit"', filter_form_html)
        self.assertIn("Reset", filter_form_html)

        # Read-only Refund Breakdown naming everywhere (never Refund Preview)
        self.assertIn("Refund Breakdown", html)
        self.assertNotIn("Refund Preview", html)

        # Active row shows inline credits and action buttons
        active_marker = f'data-teacher-student-pkg-row="{pkg_active.id}"'
        cancelled_marker = f'data-teacher-student-pkg-row="{pkg_cancelled.id}"'
        active_row = html[
            html.index(active_marker) : html.index("</tr>", html.index(active_marker))
        ]
        self.assertIn("4 avail &middot; 0 used &middot; 1 booked", active_row)
        self.assertIn("Extend Expiry", active_row)
        self.assertIn("Refund Breakdown", active_row)

        # Cancelled & Refunded row hides credits, expiry countdown, and action buttons
        cancelled_row = html[
            html.index(cancelled_marker) : html.index(
                "</tr>", html.index(cancelled_marker)
            )
        ]
        self.assertIn("Cancelled on", cancelled_row)
        self.assertIn("Refunded", cancelled_row)
        self.assertNotIn("avail", cancelled_row)
        self.assertNotIn("booked", cancelled_row)
        self.assertNotIn("of 5 total", cancelled_row)
        self.assertNotIn("Extend Expiry", cancelled_row)
        self.assertNotIn("Refund Breakdown", cancelled_row)
        self.assertNotIn("No expiration", cancelled_row)

    def test_browse_packages_modal_hides_single_lesson_card_and_shows_single_lesson_footer_link(
        self,
    ):
        # Create an active package so emptyPackagesOffersSection is not shown,
        # isolating #browsePackagesModal in the rendered response.
        StudentPackage.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            teacher=self.teacher,
            source_offer=self.standard_50,
            title="5x 50m Active",
            duration_minutes=50,
            total_credits=5,
            total_paid=Decimal("90.00"),
            regular_unit_price_snapshot=Decimal("20.00"),
            status=StudentPackage.Status.ACTIVE,
            expires_at=timezone.now() + timedelta(days=30),
        )
        res = self.student_client.get(reverse("packages:student_packages"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()

        modal_start = html.index('id="browsePackagesModal"')
        modal_end = html.index('id="cancelPackageModal"')
        modal_html = html[modal_start:modal_end]

        self.assertNotIn("Pay as you go", modal_html)
        self.assertNotIn('data-checkout-single="regular_50"', modal_html)
        self.assertIn("data-checkout-offer=", modal_html)
        self.assertIn("Looking for a single lesson?", modal_html)
        self.assertIn("Book 1 lesson", modal_html)
        self.assertIn(reverse("booking:student_booking"), modal_html)
        self.assertIn('<span class="text-nowrap">50 min</span>', modal_html)

        # Storefront landing page still retains the 1 Lesson pay-as-you-go card
        landing_res = self.student_client.get(reverse("portfolio:landing_page"))
        self.assertEqual(landing_res.status_code, 200)
        landing_html = landing_res.content.decode()
        self.assertIn("Pay as you go", landing_html)
        self.assertIn('data-checkout-single="regular_50"', landing_html)

    def test_disabled_cancel_package_button_uses_legible_styling_without_opacity_50(
        self,
    ):
        StudentPackage.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            teacher=self.teacher,
            source_offer=self.standard_50,
            title="Locked Pack",
            duration_minutes=50,
            total_credits=5,
            used_credits=0,
            reserved_credits=5,
            total_paid=Decimal("90.00"),
            regular_unit_price_snapshot=Decimal("20.00"),
            status=StudentPackage.Status.ACTIVE,
            expires_at=timezone.now() + timedelta(days=30),
        )
        res = self.student_client.get(reverse("packages:student_packages"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()
        btn_start = html.index("btn-open-cancel-package")
        btn_snippet = html[max(0, btn_start - 120) : btn_start + 120]
        self.assertIn("btn-outline-secondary", btn_snippet)
        self.assertNotIn("opacity-50", btn_snippet)

    def test_checkout_modal_displays_concise_usdt_note_and_payment_fallback_with_draft(
        self,
    ):
        start_url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.teacher_user.username},
        )
        res = self.student_client.get(reverse("packages:student_packages"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()
        self.assertIn('id="packageCheckoutModal"', html)
        note_start = html.index('id="checkoutPaymentGuidanceNote"')
        note_end = html.index("</div>", note_start)
        note_html = html[note_start:note_end]
        self.assertIn(
            "Instant checkout via USDT (BEP-20) &mdash; best direct rate with zero transfer fees.",
            note_html,
        )
        self.assertIn("Prefer another payment method?", note_html)
        self.assertIn("Message the teacher to coordinate an alternative", note_html)
        self.assertIn(f'href="{start_url}?draft=', note_html)
        self.assertNotIn("general wallet top-ups", note_html)
        self.assertNotIn("$1.00", note_html)

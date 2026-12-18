from datetime import timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from accounts.models import Tenant
from accounts.tests.base import RoleTestCase
from booking.models import Booking
from packages.models import PackageOffer, StudentPackage


class StudentDashboardRedesignTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant, _ = Tenant.objects.get_or_create(
            teacher_profile=cls.teacher,
            defaults={"name": "PR R2 03 Tenant"},
        )
        cls.student_user.timezone = "America/New_York"
        cls.student_user.save(update_fields=["timezone"])

    def _create_booking(
        self,
        *,
        status=Booking.Status.CONFIRMED,
        lesson_type=Booking.LessonType.REGULAR,
        duration_minutes=50,
        hours_offset=24,
        price=Decimal("25.00"),
        held_amount=Decimal("25.00"),
        student_package=None,
        completion_note="",
        cancellation_requested=False,
    ):
        start_at = timezone.now() + timedelta(hours=hours_offset)
        end_at = start_at + timedelta(minutes=duration_minutes)
        return Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=start_at,
            end_at=end_at,
            lesson_type=lesson_type,
            duration_minutes=duration_minutes,
            status=status,
            price=price,
            held_amount=held_amount,
            student_package=student_package,
            completion_note=completion_note,
            cancellation_requested=cancellation_requested,
        )

    def test_empty_new_student_hides_past_and_shows_welcome_card(self):
        response = self.student_client.get(reverse("booking:student_dashboard"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")

        self.assertNotIn('class="lessons-actions"', html)
        self.assertNotIn('class="pending-requests-section"', html)
        self.assertNotIn("Past Lessons", html)
        self.assertIn("btn-minimal btn-book-lesson-header", html)
        self.assertIn("bi-calendar-plus", html)
        self.assertIn("Book a Lesson", html)
        self.assertIn("Book Your First Lesson", html)
        self.assertIn(reverse("portfolio:visual_guide"), html)
        self.assertIs(response.context["show_getting_started"], True)
        self.assertIs(response.context["has_past_lessons"], False)

    def test_pending_only_student_shows_pending_strip_and_hides_past(self):
        pending = self._create_booking(
            status=Booking.Status.PENDING,
            hours_offset=48,
            price=Decimal("30.00"),
            held_amount=Decimal("30.00"),
        )
        response = self.student_client.get(reverse("booking:student_dashboard"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")

        self.assertIn('id="pendingRequestsStrip"', html)
        self.assertIn(f'data-booking-id="{pending.id}"', html)
        self.assertIn("Pending Requests", html)
        self.assertIn("Awaiting Confirmation", html)
        self.assertIn("America/New_York", html)
        self.assertIn("$30.00 reserved", html)
        self.assertIn("Cancel Request", html)
        self.assertNotIn("window.confirm", html)

        # Past Lessons stays hidden when empty
        self.assertNotIn("Past Lessons", html)
        # Should NOT show first-lesson onboarding welcome card when student already has a pending request
        self.assertNotIn("Book Your First Lesson", html)
        self.assertIn("awaiting", html.lower())

        # Pending Requests strip appears directly BELOW Upcoming Lessons
        self.assertLess(html.index("Upcoming Lessons"), html.index("Pending Requests"))

    def test_returning_student_with_past_lessons_sees_compact_empty_state_without_getting_started(
        self,
    ):
        self._create_booking(
            status=Booking.Status.COMPLETED,
            hours_offset=-48,
        )
        response = self.student_client.get(reverse("booking:student_dashboard"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")

        self.assertIs(response.context["show_getting_started"], False)
        self.assertIs(response.context["has_past_lessons"], True)
        self.assertIn('id="returningStudentEmptyState"', html)
        self.assertIn("No upcoming lessons", html)
        self.assertIn("Pick a time slot to keep your progress going.", html)
        self.assertNotIn("Getting Started", html)
        self.assertNotIn("Ready to start learning?", html)
        self.assertNotIn("Book Your First Lesson", html)
        self.assertNotIn("first lesson", html.lower())
        self.assertNotIn(reverse("portfolio:visual_guide"), html)
        self.assertNotIn("How booking &amp; payments work", html)
        self.assertIn("Past Lessons", html)

    def test_pending_only_student_pluralizes_multiple_pending_requests(self):
        self._create_booking(status=Booking.Status.PENDING, hours_offset=48)
        self._create_booking(status=Booking.Status.PENDING, hours_offset=72)

        response = self.student_client.get(reverse("booking:student_dashboard"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")

        self.assertIs(response.context["show_getting_started"], False)
        self.assertIs(response.context["has_past_lessons"], False)
        self.assertIn('id="pendingOnlyEmptyState"', html)
        self.assertIn(
            "No confirmed lessons yet. Your pending requests below are awaiting teacher confirmation.",
            html,
        )
        self.assertNotIn("Book Your First Lesson", html)

    def test_returning_student_with_pending_requests_drops_yet_and_pluralizes(self):
        self._create_booking(status=Booking.Status.COMPLETED, hours_offset=-48)
        self._create_booking(status=Booking.Status.PENDING, hours_offset=48)

        single_resp = self.student_client.get(reverse("booking:student_dashboard"))
        self.assertEqual(single_resp.status_code, 200)
        single_html = single_resp.content.decode("utf-8")
        self.assertIs(single_resp.context["show_getting_started"], False)
        self.assertIs(single_resp.context["has_past_lessons"], True)
        self.assertIn('id="pendingOnlyEmptyState"', single_html)
        self.assertIn(
            "No upcoming confirmed lessons. Your pending request below is awaiting teacher confirmation.",
            single_html,
        )
        self.assertNotIn("No confirmed lessons yet", single_html)
        self.assertNotIn("Book Your First Lesson", single_html)
        self.assertNotIn("Getting Started", single_html)

        self._create_booking(status=Booking.Status.PENDING, hours_offset=72)
        multi_resp = self.student_client.get(reverse("booking:student_dashboard"))
        self.assertEqual(multi_resp.status_code, 200)
        multi_html = multi_resp.content.decode("utf-8")
        self.assertIn(
            "No upcoming confirmed lessons. Your pending requests below are awaiting teacher confirmation.",
            multi_html,
        )

    def test_cancelled_and_expired_only_student_sees_getting_started_banner(self):
        self._create_booking(status=Booking.Status.CANCELLED, hours_offset=-48)
        self._create_booking(status=Booking.Status.EXPIRED, hours_offset=-24)
        self._create_booking(status=Booking.Status.CANCELLED, hours_offset=48)

        response = self.student_client.get(reverse("booking:student_dashboard"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")

        self.assertIs(response.context["has_past_lessons"], False)
        self.assertIs(response.context["show_getting_started"], True)
        self.assertIn("Getting Started", html)
        self.assertIn("Book Your First Lesson", html)
        self.assertIn(reverse("portfolio:visual_guide"), html)
        self.assertNotIn('id="returningStudentEmptyState"', html)
        self.assertNotIn("Past Lessons", html)

    def test_returning_student_checks_full_queryset_beyond_page_size_and_awaiting_past(
        self,
    ):
        for i in range(7):
            self._create_booking(
                status=Booking.Status.COMPLETED,
                hours_offset=-(i + 1) * 24,
            )
        # Also test a past confirmed lesson past the post-end grace window
        self._create_booking(
            status=Booking.Status.CONFIRMED,
            hours_offset=-5,
        )

        response = self.student_client.get(reverse("booking:student_dashboard"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")

        self.assertIs(response.context["has_past_lessons"], True)
        self.assertIs(response.context["show_getting_started"], False)
        self.assertTrue(response.context["past_has_next"])
        self.assertIn('id="returningStudentEmptyState"', html)
        self.assertNotIn("Book Your First Lesson", html)

    def test_teacher_dashboard_empty_upcoming_state_unaffected(self):
        response = self.teacher_client.get(reverse("booking:teacher_dashboard"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertIn("You don't have any upcoming lessons.", html)
        self.assertNotIn('id="returningStudentEmptyState"', html)
        self.assertNotIn('id="pendingOnlyEmptyState"', html)
        self.assertNotIn("Book Your First Lesson", html)

    def test_populated_student_dashboard_orders_upcoming_pending_past_and_uses_edge_arrows(
        self,
    ):
        self._create_booking(status=Booking.Status.PENDING, hours_offset=72)
        self._create_booking(status=Booking.Status.CONFIRMED, hours_offset=24)
        self._create_booking(
            status=Booking.Status.COMPLETED,
            hours_offset=-48,
            completion_note="Great progress on idioms.",
        )

        response = self.student_client.get(reverse("booking:student_dashboard"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")

        self.assertNotIn('class="lessons-actions"', html)
        self.assertNotIn("section-scroll-arrows", html)
        self.assertIn("scroll-arrow-left", html)
        self.assertIn("scroll-arrow-right", html)
        self.assertLess(html.index("Upcoming Lessons"), html.index("Pending Requests"))
        self.assertLess(html.index("Pending Requests"), html.index("Past Lessons"))


class UnifiedLessonCardsTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant, _ = Tenant.objects.get_or_create(
            teacher_profile=cls.teacher,
            defaults={"name": "Unified Cards Tenant"},
        )
        cls.offer = PackageOffer.objects.create(
            tenant=cls.tenant,
            teacher=cls.teacher,
            title="5-Pack 50m",
            duration_minutes=50,
            lesson_count=5,
            pricing_mode=PackageOffer.PricingMode.FIXED_PRICE,
            fixed_total_price=Decimal("100.00"),
            validity_days=60,
        )
        cls.pkg = StudentPackage.objects.create(
            tenant=cls.tenant,
            student=cls.student_user,
            teacher=cls.teacher,
            source_offer=cls.offer,
            title=cls.offer.title,
            duration_minutes=50,
            total_credits=5,
            used_credits=0,
            reserved_credits=1,
            total_paid=Decimal("100.00"),
            regular_unit_price_snapshot=Decimal("25.00"),
            expires_at=timezone.now() + timedelta(days=30),
        )

    def _create_booking(self, **kwargs):
        defaults = {
            "student": self.student_user,
            "teacher": self.teacher,
            "start_at": timezone.now() + timedelta(days=2),
            "end_at": timezone.now() + timedelta(days=2, minutes=50),
            "lesson_type": Booking.LessonType.REGULAR,
            "duration_minutes": 50,
            "status": Booking.Status.CONFIRMED,
            "price": Decimal("25.00"),
            "held_amount": Decimal("25.00"),
        }
        defaults.update(kwargs)
        return Booking.objects.create(**defaults)

    def test_upcoming_cards_hide_regular_pill_and_merge_duration_in_ssr_and_ajax(self):
        regular_pkg = self._create_booking(
            start_at=timezone.now() + timedelta(days=2),
            end_at=timezone.now() + timedelta(days=2, minutes=50),
            lesson_type=Booking.LessonType.REGULAR,
            duration_minutes=50,
            student_package=self.pkg,
        )
        trial = self._create_booking(
            start_at=timezone.now() + timedelta(days=3),
            end_at=timezone.now() + timedelta(days=3, minutes=25),
            lesson_type=Booking.LessonType.TRIAL,
            duration_minutes=25,
        )

        for url_name, client in (
            ("booking:student_dashboard", self.student_client),
            ("booking:teacher_dashboard", self.teacher_client),
        ):
            for params in ({}, {"section": "upcoming", "page": 1}):
                headers = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"} if params else {}
                resp = client.get(reverse(url_name), params, **headers)
                self.assertEqual(resp.status_code, 200)
                html = resp.content.decode("utf-8")

                self.assertIn(f'id="booking-{regular_pkg.id}"', html)
                self.assertIn(f'id="booking-{trial.id}"', html)
                self.assertIn('data-lesson-type="Regular Lesson"', html)
                self.assertNotIn(
                    '<span class="badge-lesson-type">Regular Lesson</span>', html
                )
                self.assertIn(
                    '<span class="badge-lesson-type">Trial Lesson</span>', html
                )
                self.assertNotIn("badge-package-credit", html)
                self.assertIn("lesson-card-time-sep", html)
                self.assertIn('<span class="badge-duration">50 min</span>', html)
                self.assertIn('<span class="badge-duration">25 min</span>', html)

    def test_live_package_lesson_shows_live_now_without_package_card_badge(self):
        now = timezone.now()
        self._create_booking(
            start_at=now - timedelta(minutes=10),
            end_at=now + timedelta(minutes=40),
            lesson_type=Booking.LessonType.REGULAR,
            duration_minutes=50,
            student_package=self.pkg,
        )

        resp = self.student_client.get(reverse("booking:student_dashboard"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("Live Now", html)
        self.assertNotIn("badge-package-credit", html)

    def test_past_cards_surface_note_indicator_and_hide_regular_pill_in_ssr_and_ajax(
        self,
    ):
        now = timezone.now()
        past_with_note = self._create_booking(
            start_at=now - timedelta(days=2),
            end_at=now - timedelta(days=2) + timedelta(minutes=50),
            lesson_type=Booking.LessonType.REGULAR,
            duration_minutes=50,
            status=Booking.Status.COMPLETED,
            completion_note="Reviewed past tense.",
            student_package=self.pkg,
        )
        past_trial_no_note = self._create_booking(
            start_at=now - timedelta(days=1),
            end_at=now - timedelta(days=1) + timedelta(minutes=25),
            lesson_type=Booking.LessonType.TRIAL,
            duration_minutes=25,
            status=Booking.Status.COMPLETED,
            completion_note="",
        )

        for url_name, client in (
            ("booking:student_dashboard", self.student_client),
            ("booking:teacher_dashboard", self.teacher_client),
        ):
            for params in ({}, {"section": "past", "page": 1}):
                headers = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"} if params else {}
                resp = client.get(reverse(url_name), params, **headers)
                self.assertEqual(resp.status_code, 200)
                html = resp.content.decode("utf-8")

                self.assertIn("lesson-card-past", html)
                self.assertIn(f'data-booking-id="{past_with_note.id}"', html)
                self.assertIn(f'data-booking-id="{past_trial_no_note.id}"', html)
                self.assertIn('data-lesson-type="Regular Lesson"', html)
                self.assertNotIn(
                    '<span class="badge-lesson-type">Regular Lesson</span>', html
                )
                self.assertIn(
                    '<span class="badge-lesson-type">Trial Lesson</span>', html
                )
                self.assertIn("badge-lesson-note", html)
                self.assertIn("Lesson Note", html)
                self.assertNotIn("badge-package-credit", html)
                self.assertIn("lesson-card-time-sep", html)
                if client is self.student_client:
                    self.assertIn("badge-leave-review", html)
                    self.assertIn("Leave review", html)
                    self.assertIn("bi-star", html)

    def test_past_cards_render_compact_rating_chip_instead_of_standalone_star_row(self):
        from booking.models import Review

        now = timezone.now()
        reviewed_booking = self._create_booking(
            start_at=now - timedelta(days=2),
            end_at=now - timedelta(days=2) + timedelta(minutes=50),
            lesson_type=Booking.LessonType.REGULAR,
            duration_minutes=50,
            status=Booking.Status.COMPLETED,
        )
        Review.objects.create(
            student=self.student_user,
            booking=reviewed_booking,
            rating=5,
            comment="Awesome!",
        )

        for url_name, client in (
            ("booking:student_dashboard", self.student_client),
            ("booking:teacher_dashboard", self.teacher_client),
        ):
            for params in ({}, {"section": "past", "page": 1}):
                headers = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"} if params else {}
                resp = client.get(reverse(url_name), params, **headers)
                self.assertEqual(resp.status_code, 200)
                html = resp.content.decode("utf-8")
                self.assertIn("badge-rating-chip", html)
                self.assertIn("bi-star-fill", html)
                self.assertNotIn('class="review-stars"', html)


class TeacherDashboardCleanupTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile

    def test_teacher_dashboard_moves_availability_to_top_actions_and_removes_tools_section(
        self,
    ):
        response = self.teacher_client.get(reverse("booking:teacher_dashboard"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")

        self.assertNotIn("teacher-tools-section", html)
        self.assertNotIn("Teacher Tools", html)
        self.assertIn('id="scheduleModal"', html)

        # Availability button sits inside .lessons-actions-inline alongside Lesson Requests & Pending Reviews
        actions_start = html.index('class="lessons-actions-inline"')
        lessons_row_start = html.index('class="lessons-row"')
        actions_block = html[actions_start:lessons_row_start]
        self.assertIn('data-bs-target="#lessonRequestsModal"', actions_block)
        self.assertIn('data-bs-target="#pendingReviewsModal"', actions_block)
        self.assertIn('data-bs-target="#scheduleModal"', actions_block)
        self.assertIn("Availability", actions_block)


class LessonDetailModalPolishTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.teacher_user.timezone = "Europe/London"
        cls.teacher_user.save(update_fields=["timezone"])
        cls.student_user.timezone = "America/Chicago"
        cls.student_user.save(update_fields=["timezone"])
        cls.tenant, _ = Tenant.objects.get_or_create(
            teacher_profile=cls.teacher,
            defaults={"name": "Modal Polish Tenant"},
        )
        cls.offer = PackageOffer.objects.create(
            tenant=cls.tenant,
            teacher=cls.teacher,
            title="5-Lesson Pack",
            duration_minutes=50,
            lesson_count=5,
            pricing_mode=PackageOffer.PricingMode.FIXED_PRICE,
            fixed_total_price=Decimal("95.00"),
            validity_days=60,
        )
        cls.pkg = StudentPackage.objects.create(
            tenant=cls.tenant,
            student=cls.student_user,
            teacher=cls.teacher,
            source_offer=cls.offer,
            title=cls.offer.title,
            duration_minutes=50,
            total_credits=5,
            used_credits=0,
            reserved_credits=1,
            total_paid=Decimal("95.00"),
            regular_unit_price_snapshot=Decimal("25.00"),
            expires_at=timezone.now() + timedelta(days=30),
        )

    def _create_booking(self, **kwargs):
        defaults = {
            "student": self.student_user,
            "teacher": self.teacher,
            "start_at": timezone.now() + timedelta(days=3),
            "end_at": timezone.now() + timedelta(days=3, minutes=50),
            "lesson_type": Booking.LessonType.REGULAR,
            "duration_minutes": 50,
            "status": Booking.Status.CONFIRMED,
            "price": Decimal("25.00"),
            "held_amount": Decimal("25.00"),
        }
        defaults.update(kwargs)
        return Booking.objects.create(**defaults)

    def test_modal_shows_viewer_timezone_circular_chat_icon_and_footer_cancel(self):
        booking = self._create_booking(
            student_package=self.pkg,
            held_amount=Decimal("19.00"),
        )

        student_resp = self.student_client.get(
            reverse("booking:lesson_detail_student", kwargs={"booking_id": booking.id})
        )
        self.assertEqual(student_resp.status_code, 200)
        s_html = student_resp.content.decode("utf-8")
        self.assertIn("(America/Chicago)", s_html)
        self.assertIn('title="Message teacher"', s_html)
        self.assertNotIn("<span>Message</span>", s_html)
        self.assertIn("5-Lesson Pack · 50 min · $19.00 value", s_html)
        self.assertNotIn("($19.00 value)", s_html)
        self.assertIn("lesson-detail-notice notice-neutral", s_html)
        self.assertIn('class="modal-footer lesson-detail-footer"', s_html)
        self.assertIn('id="cancelLessonConfirm"', s_html)

        teacher_resp = self.teacher_client.get(
            reverse("booking:lesson_detail", kwargs={"booking_id": booking.id})
        )
        self.assertEqual(teacher_resp.status_code, 200)
        t_html = teacher_resp.content.decode("utf-8")
        self.assertIn("(Europe/London)", t_html)
        self.assertIn('title="Message student"', t_html)
        self.assertIn('class="modal-footer lesson-detail-footer"', t_html)

    def test_modal_dispute_resolved_copy_distinguishes_package_vs_wallet(self):
        pkg_resolved = self._create_booking(
            start_at=timezone.now() - timedelta(days=3),
            end_at=timezone.now() - timedelta(days=3) + timedelta(minutes=50),
            status=Booking.Status.RESOLVED,
            student_package=self.pkg,
            held_amount=Decimal("19.00"),
        )
        wallet_resolved = self._create_booking(
            start_at=timezone.now() - timedelta(days=2),
            end_at=timezone.now() - timedelta(days=2) + timedelta(minutes=50),
            status=Booking.Status.RESOLVED,
            price=Decimal("28.50"),
            held_amount=Decimal("28.50"),
        )

        pkg_resp = self.student_client.get(
            reverse(
                "booking:lesson_detail_student", kwargs={"booking_id": pkg_resolved.id}
            )
        )
        self.assertEqual(pkg_resp.status_code, 200)
        pkg_html = pkg_resp.content.decode("utf-8")
        self.assertIn("lesson-detail-notice notice-success", pkg_html)
        self.assertIn(
            "Resolved in your favor — 1 credit has been returned to your package.",
            pkg_html,
        )

        wallet_resp = self.student_client.get(
            reverse(
                "booking:lesson_detail_student",
                kwargs={"booking_id": wallet_resolved.id},
            )
        )
        self.assertEqual(wallet_resp.status_code, 200)
        wallet_html = wallet_resp.content.decode("utf-8")
        self.assertIn("lesson-detail-notice notice-success", wallet_html)
        self.assertIn(
            "Resolved in your favor — $28.50 has been returned to your Available Balance.",
            wallet_html,
        )

    def test_modal_completed_lesson_renders_interactive_star_review_picker(self):
        completed = self._create_booking(
            start_at=timezone.now() - timedelta(days=2),
            end_at=timezone.now() - timedelta(days=2) + timedelta(minutes=50),
            status=Booking.Status.COMPLETED,
        )

        resp = self.student_client.get(
            reverse(
                "booking:lesson_detail_student", kwargs={"booking_id": completed.id}
            )
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn('id="reviewRatingPicker"', html)
        self.assertIn('id="reviewRatingFeedback"', html)
        self.assertIn('class="review-star-label"', html)
        self.assertIn("★", html)
        self.assertIn('aria-label="5 out of 5 stars"', html)

    def test_modal_disputing_and_awaiting_use_notice_warning(self):
        disputing = self._create_booking(
            start_at=timezone.now() - timedelta(hours=5),
            end_at=timezone.now() - timedelta(hours=4),
            status=Booking.Status.DISPUTING,
            dispute_reason="Audio dropped",
        )
        awaiting = self._create_booking(
            start_at=timezone.now() - timedelta(hours=3),
            end_at=timezone.now() - timedelta(hours=2),
            status=Booking.Status.CONFIRMED,
        )

        d_resp = self.student_client.get(
            reverse(
                "booking:lesson_detail_student", kwargs={"booking_id": disputing.id}
            )
        )
        self.assertContains(d_resp, "lesson-detail-notice notice-warning")

        a_resp = self.student_client.get(
            reverse("booking:lesson_detail_student", kwargs={"booking_id": awaiting.id})
        )
        self.assertContains(a_resp, "lesson-detail-notice notice-warning")
        self.assertContains(a_resp, 'class="modal-footer lesson-detail-footer"')
        self.assertContains(a_resp, 'id="openDisputeBtn"')

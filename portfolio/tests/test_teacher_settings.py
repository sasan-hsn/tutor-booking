from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from accounts.models import User
from accounts.tests.base import RoleTestCase
from portfolio.forms import TeacherBookingSettingsForm, TeacherPortfolioSettingsForm
from portfolio.models import Certificate, ContactChannel


def _make_test_gif(name: str = "test.gif") -> SimpleUploadedFile:
    tiny_gif = (
        b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!"
        b"\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01"
        b"\x00\x00\x02\x02D\x01\x00;"
    )
    return SimpleUploadedFile(name, tiny_gif, content_type="image/gif")


class TeacherAccountSettingsTests(RoleTestCase):
    def test_get_renders_form_with_current_values(self):
        response = self.teacher_client.get(
            reverse("portfolio:teacher_settings_account")
        )
        self.assertEqual(response.status_code, 200)

    def test_password_form_does_not_autofocus_old_password(self):
        response = self.teacher_client.get(
            reverse("portfolio:teacher_settings_account")
        )
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('id="id_old_password"', html)
        self.assertNotIn("autofocus", html)

    def test_valid_post_updates_user(self):
        response = self.teacher_client.post(
            reverse("portfolio:teacher_settings_account"),
            {
                "username": self.teacher_user.username,
                "email": self.teacher_user.email,
                "first_name": "Mary",
                "last_name": "Smith",
                "timezone": "UTC",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.teacher_user.refresh_from_db()
        self.assertEqual(self.teacher_user.first_name, "Mary")
        self.assertEqual(self.teacher_user.last_name, "Smith")

    def test_duplicate_username_shows_form_error_not_500(self):
        User.objects.create_user(
            username="taken_name", password="x", role=User.Role.STUDENT
        )
        response = self.teacher_client.post(
            reverse("portfolio:teacher_settings_account"),
            {
                "username": "taken_name",
                "first_name": "Mary",
                "last_name": "Smith",
                "timezone": "UTC",
            },
        )
        self.assertEqual(response.status_code, 200)  # re-renders form, no redirect
        self.assertContains(response, "already taken")

    def test_account_settings_renders_cards_readonly_email_verified_change_email_and_security(
        self,
    ):
        self.teacher_user.is_email_verified = True
        self.teacher_user.save(update_fields=["is_email_verified"])
        response = self.teacher_client.get(
            reverse("portfolio:teacher_settings_account")
        )
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("max-width: 820px", html)
        self.assertIn("Save Changes", html)
        self.assertIn(self.teacher_user.email, html)
        self.assertIn("Verified", html)
        self.assertIn("Change email", html)
        self.assertIn('id="changeEmailModal"', html)
        self.assertIn('id="changePasswordForm"', html)

    def test_account_settings_upload_and_remove_avatar(self):
        avatar = _make_test_gif("avatar.gif")
        res = self.teacher_client.post(
            reverse("portfolio:teacher_settings_account"),
            {
                "username": self.teacher_user.username,
                "first_name": "Mary",
                "last_name": "Smith",
                "timezone": "UTC",
                "profile_picture": avatar,
            },
        )
        self.assertRedirects(res, reverse("portfolio:teacher_settings_account"))
        profile = self.teacher_user.teacher_profile
        profile.refresh_from_db()
        self.assertTrue(bool(profile.profile_picture))

        get_res = self.teacher_client.get(reverse("portfolio:teacher_settings_account"))
        self.assertContains(get_res, 'name="remove_avatar"')
        self.assertContains(get_res, "Remove Photo")

        res_remove = self.teacher_client.post(
            reverse("portfolio:teacher_settings_account"),
            {
                "username": self.teacher_user.username,
                "first_name": "Mary",
                "last_name": "Smith",
                "timezone": "UTC",
                "remove_avatar": "1",
            },
        )
        self.assertRedirects(res_remove, reverse("portfolio:teacher_settings_account"))
        profile.refresh_from_db()
        self.assertFalse(bool(profile.profile_picture))

    def test_account_settings_change_email_modal_flow_preserves_profile(self):
        self.teacher_user.first_name = "Mary"
        self.teacher_user.last_name = "Smith"
        self.teacher_user.save(update_fields=["first_name", "last_name"])

        res = self.teacher_client.post(
            reverse("portfolio:teacher_settings_account"),
            {"email": "newteacher@example.com"},
            follow=True,
        )
        self.assertRedirects(res, reverse("portfolio:teacher_settings_account"))
        self.teacher_user.refresh_from_db()
        self.assertEqual(self.teacher_user.pending_email, "newteacher@example.com")
        self.assertEqual(self.teacher_user.first_name, "Mary")
        self.assertEqual(self.teacher_user.last_name, "Smith")
        html = res.content.decode()
        self.assertIn("Pending confirmation:", html)
        self.assertIn('id="settingsToastMessages"', html)

        # Duplicate email re-opens modal with inline error
        User.objects.create_user(
            username="taken_email_user",
            email="taken@example.com",
            password="x",
            role=User.Role.STUDENT,
        )
        dup_res = self.teacher_client.post(
            reverse("portfolio:teacher_settings_account"),
            {"email": "taken@example.com"},
        )
        self.assertEqual(dup_res.status_code, 200)
        dup_html = dup_res.content.decode()
        self.assertIn('id="changeEmailModal"', dup_html)
        self.assertIn('data-auto-open-modal="true"', dup_html)
        self.assertIn("already exists", dup_html)

        # Blank email submission in Change Email modal re-opens modal with inline error
        blank_res = self.teacher_client.post(
            reverse("portfolio:teacher_settings_account"),
            {"email": ""},
        )
        self.assertEqual(blank_res.status_code, 200)
        blank_html = blank_res.content.decode()
        self.assertIn('data-auto-open-modal="true"', blank_html)
        self.assertIn("This field is required.", blank_html)

    def test_teacher_change_password_validates_enforces_role_and_preserves_session(
        self,
    ):
        url = reverse("portfolio:teacher_change_password")
        self.assertEqual(self.student_client.post(url, {}).status_code, 403)

        self.teacher_user.set_password("OldTeacherPass123!")
        self.teacher_user.save()
        self.teacher_client.force_login(self.teacher_user)

        bad_res = self.teacher_client.post(
            url,
            {
                "old_password": "WrongPassword!",
                "new_password1": "NewTeacherPass456!",
                "new_password2": "NewTeacherPass456!",
            },
        )
        self.assertEqual(bad_res.status_code, 200)
        self.teacher_user.refresh_from_db()
        self.assertTrue(self.teacher_user.check_password("OldTeacherPass123!"))

        good_res = self.teacher_client.post(
            url,
            {
                "old_password": "OldTeacherPass123!",
                "new_password1": "NewTeacherPass456!",
                "new_password2": "NewTeacherPass456!",
            },
            follow=True,
        )
        self.assertRedirects(good_res, reverse("portfolio:teacher_settings_account"))
        self.teacher_user.refresh_from_db()
        self.assertTrue(self.teacher_user.check_password("NewTeacherPass456!"))
        self.assertIn("_auth_user_id", self.teacher_client.session)
        self.assertIn("Password updated.", good_res.content.decode())


class TeacherPortfolioSettingsTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile

    def test_valid_post_updates_profile(self):
        response = self.teacher_client.post(
            reverse("portfolio:teacher_settings_portfolio"),
            {
                "headline": "Learn English fast",
                "bio": "I love teaching.",
                "teaching_philosophy": "Practice makes perfect.",
                "intro_video_url": "https://youtube.com/embed/xyz",
                "contact_email": "mary@example.com",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.headline, "Learn English fast")

    def test_certificate_add_returns_json_and_persists(self):
        response = self.teacher_client.post(
            reverse("portfolio:teacher_certificate_add"),
            {
                "title": "TEFL Certificate",
                "issued_by": "Cambridge",
                "issue_date": "2022-01-01",
                "certificate_number": "",
                "credential_url": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Certificate.objects.count(), 1)
        cert = Certificate.objects.first()
        self.assertEqual(cert.teacher, self.teacher)

    def test_certificate_delete_removes_it(self):
        cert = Certificate.objects.create(
            teacher=self.teacher, title="X", issued_by="Y"
        )
        response = self.teacher_client.post(
            reverse(
                "portfolio:teacher_certificate_delete",
                kwargs={"certificate_id": cert.id},
            )
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Certificate.objects.filter(id=cert.id).exists())

    def test_teacher_cannot_delete_another_teachers_certificate(self):
        other_teacher_user = User.objects.create_user(
            username="other_teacher", password="x", role=User.Role.TEACHER
        )
        other_cert = Certificate.objects.create(
            teacher=other_teacher_user.teacher_profile, title="Not yours", issued_by="Z"
        )
        response = self.teacher_client.post(
            reverse(
                "portfolio:teacher_certificate_delete",
                kwargs={"certificate_id": other_cert.id},
            )
        )
        self.assertEqual(response.status_code, 404)
        self.assertTrue(Certificate.objects.filter(id=other_cert.id).exists())

    def test_portfolio_settings_renders_card_layout_cover_preview_social_grid_and_toast(
        self,
    ):
        self.teacher.hero_image = _make_test_gif("cover.gif")
        self.teacher.save()
        Certificate.objects.create(
            teacher=self.teacher,
            title="CELTA",
            issued_by="Cambridge",
            issue_date="2021-06-15",
        )

        get_res = self.teacher_client.get(
            reverse("portfolio:teacher_settings_portfolio")
        )
        self.assertEqual(get_res.status_code, 200)
        html = get_res.content.decode()
        self.assertIn("max-width: 820px", html)
        self.assertIn('id="portfolioSettingsForm"', html)
        self.assertIn('id="portfolioStickySaveBar"', html)
        self.assertIn("Changes here save immediately.", html)
        self.assertIn("Save Changes", html)
        self.assertIn(self.teacher.hero_image.url, html)
        self.assertIn("Social &amp; Contact Links", html)
        self.assertIn('id="certificatesList"', html)
        self.assertIn("CELTA — Cambridge (2021)", html)
        self.assertIn('id="certificateAddForm"', html)

        post_res = self.teacher_client.post(
            reverse("portfolio:teacher_settings_portfolio"),
            {
                "headline": "Updated Headline",
                "bio": "Bio",
                "teaching_philosophy": "Phil",
                "intro_video_url": "",
                "contact_email": "mary@example.com",
            },
            follow=True,
        )
        self.assertRedirects(post_res, reverse("portfolio:teacher_settings_portfolio"))
        post_html = post_res.content.decode()
        self.assertIn('id="settingsToastMessages"', post_html)
        self.assertIn("Portfolio updated.", post_html)

    def _portfolio_base_payload(self, **overrides):
        data = {
            "headline": "Learn English fast",
            "bio": "I love teaching.",
            "teaching_philosophy": "Practice makes perfect.",
            "intro_video_url": "",
            "intro_video_aspect": "auto",
            "contact_email": "",
        }
        data.update(overrides)
        return data

    def test_portfolio_settings_can_add_edit_reorder_and_remove_contact_channels(self):
        url = reverse("portfolio:teacher_settings_portfolio")
        get_res = self.teacher_client.get(url)
        self.assertEqual(get_res.status_code, 200)
        html = get_res.content.decode()
        self.assertIn('id="contactChannelsList"', html)
        self.assertIn('id="addContactChannelBtn"', html)
        for label in (
            "WhatsApp",
            "LINE",
            "WeChat",
            "Zalo",
            "Telegram",
            "Instagram",
            "KakaoTalk",
            "Other",
        ):
            self.assertIn(label, html)

        # Add 3 channels (LINE ID, WeChat ID, Other custom label)
        add_res = self.teacher_client.post(
            url,
            self._portfolio_base_payload(
                **{
                    "channels-TOTAL_FORMS": "3",
                    "channels-INITIAL_FORMS": "0",
                    "channels-MIN_NUM_FORMS": "0",
                    "channels-MAX_NUM_FORMS": "6",
                    "channels-0-id": "",
                    "channels-0-platform": "line",
                    "channels-0-custom_label": "",
                    "channels-0-value": "mary_line_id",
                    "channels-0-sort_order": "0",
                    "channels-1-id": "",
                    "channels-1-platform": "wechat",
                    "channels-1-custom_label": "",
                    "channels-1-value": "MaryWX88",
                    "channels-1-sort_order": "1",
                    "channels-2-id": "",
                    "channels-2-platform": "other",
                    "channels-2-custom_label": "Viber",
                    "channels-2-value": "https://viber.com/mary",
                    "channels-2-sort_order": "2",
                }
            ),
        )
        self.assertRedirects(add_res, url)
        channels = list(self.teacher.contact_channels.order_by("sort_order", "id"))
        self.assertEqual(len(channels), 3)
        self.assertEqual(
            [(c.platform, c.custom_label, c.value, c.sort_order) for c in channels],
            [
                ("line", "", "mary_line_id", 0),
                ("wechat", "", "MaryWX88", 1),
                ("other", "Viber", "https://viber.com/mary", 2),
            ],
        )

        # Reorder (swap 0 and 1), edit 1, and delete 2
        edit_res = self.teacher_client.post(
            url,
            self._portfolio_base_payload(
                **{
                    "channels-TOTAL_FORMS": "3",
                    "channels-INITIAL_FORMS": "3",
                    "channels-MIN_NUM_FORMS": "0",
                    "channels-MAX_NUM_FORMS": "6",
                    "channels-0-id": str(channels[0].id),
                    "channels-0-platform": "line",
                    "channels-0-custom_label": "",
                    "channels-0-value": "mary_line_updated",
                    "channels-0-sort_order": "1",
                    "channels-1-id": str(channels[1].id),
                    "channels-1-platform": "wechat",
                    "channels-1-custom_label": "",
                    "channels-1-value": "MaryWX88",
                    "channels-1-sort_order": "0",
                    "channels-2-id": str(channels[2].id),
                    "channels-2-platform": "other",
                    "channels-2-custom_label": "Viber",
                    "channels-2-value": "https://viber.com/mary",
                    "channels-2-sort_order": "2",
                    "channels-2-DELETE": "on",
                }
            ),
        )
        self.assertRedirects(edit_res, url)
        updated = list(self.teacher.contact_channels.order_by("sort_order", "id"))
        self.assertEqual(
            [(c.platform, c.value, c.sort_order) for c in updated],
            [
                ("wechat", "MaryWX88", 0),
                ("line", "mary_line_updated", 1),
            ],
        )

    def test_portfolio_settings_enforces_max_6_contact_channels(self):
        url = reverse("portfolio:teacher_settings_portfolio")
        payload = self._portfolio_base_payload(
            **{
                "channels-TOTAL_FORMS": "7",
                "channels-INITIAL_FORMS": "0",
                "channels-MIN_NUM_FORMS": "0",
                "channels-MAX_NUM_FORMS": "6",
            }
        )
        for idx in range(7):
            payload.update(
                {
                    f"channels-{idx}-id": "",
                    f"channels-{idx}-platform": "line",
                    f"channels-{idx}-custom_label": "",
                    f"channels-{idx}-value": f"line_id_{idx}",
                    f"channels-{idx}-sort_order": str(idx),
                }
            )
        res = self.teacher_client.post(url, payload)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.teacher.contact_channels.count(), 0)
        self.assertContains(res, "6")

    def test_portfolio_settings_rejects_unsafe_url_schemes_and_missing_other_label(
        self,
    ):
        url = reverse("portfolio:teacher_settings_portfolio")
        for unsafe_val in (
            "javascript:alert(1)",
            "http://example.com/chat",
            "data:text/html,hi",
            "//evil.example.com",
        ):
            with self.subTest(unsafe_val=unsafe_val):
                res = self.teacher_client.post(
                    url,
                    self._portfolio_base_payload(
                        **{
                            "channels-TOTAL_FORMS": "1",
                            "channels-INITIAL_FORMS": "0",
                            "channels-MIN_NUM_FORMS": "0",
                            "channels-MAX_NUM_FORMS": "6",
                            "channels-0-id": "",
                            "channels-0-platform": "line",
                            "channels-0-custom_label": "",
                            "channels-0-value": unsafe_val,
                            "channels-0-sort_order": "0",
                        }
                    ),
                )
                self.assertEqual(res.status_code, 200)
                self.assertEqual(self.teacher.contact_channels.count(), 0)

        missing_label_res = self.teacher_client.post(
            url,
            self._portfolio_base_payload(
                **{
                    "channels-TOTAL_FORMS": "1",
                    "channels-INITIAL_FORMS": "0",
                    "channels-MIN_NUM_FORMS": "0",
                    "channels-MAX_NUM_FORMS": "6",
                    "channels-0-id": "",
                    "channels-0-platform": "other",
                    "channels-0-custom_label": "",
                    "channels-0-value": "my_custom_id",
                    "channels-0-sort_order": "0",
                }
            ),
        )
        self.assertEqual(missing_label_res.status_code, 200)
        self.assertEqual(self.teacher.contact_channels.count(), 0)

    def test_portfolio_settings_can_replace_channel_at_6_channel_cap(self):
        existing = [
            ContactChannel.objects.create(
                teacher=self.teacher,
                platform=ContactChannel.Platform.LINE,
                value=f"line_old_{idx}",
                sort_order=idx,
            )
            for idx in range(ContactChannel.MAX_CHANNELS_PER_TEACHER)
        ]
        url = reverse("portfolio:teacher_settings_portfolio")
        payload = self._portfolio_base_payload(
            **{
                "channels-TOTAL_FORMS": "7",
                "channels-INITIAL_FORMS": "6",
                "channels-MIN_NUM_FORMS": "0",
                "channels-MAX_NUM_FORMS": "6",
            }
        )
        for idx, ch in enumerate(existing):
            payload.update(
                {
                    f"channels-{idx}-id": str(ch.id),
                    f"channels-{idx}-platform": ch.platform,
                    f"channels-{idx}-custom_label": ch.custom_label,
                    f"channels-{idx}-value": ch.value,
                    f"channels-{idx}-sort_order": str(idx),
                }
            )
        payload["channels-0-DELETE"] = "on"
        payload.update(
            {
                "channels-6-id": "",
                "channels-6-platform": "wechat",
                "channels-6-custom_label": "",
                "channels-6-value": "MaryReplacementWX",
                "channels-6-sort_order": "6",
            }
        )

        res = self.teacher_client.post(url, payload)
        self.assertEqual(res.status_code, 302)
        saved_values = list(
            self.teacher.contact_channels.order_by("sort_order", "id").values_list(
                "value", flat=True
            )
        )
        self.assertEqual(len(saved_values), ContactChannel.MAX_CHANNELS_PER_TEACHER)
        self.assertNotIn("line_old_0", saved_values)
        self.assertIn("MaryReplacementWX", saved_values)


class TeacherBookingSettingsTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile

    def test_valid_post_updates_profile(self):
        response = self.teacher_client.post(
            reverse("portfolio:teacher_settings_booking"),
            {
                "lesson_price": "50.00",
                "lesson_price_25": "28.00",
                "offers_trial": "on",
                "trial_price": "15.00",
                "instant_tutoring_enabled": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.lesson_price, Decimal("50.00"))
        self.assertEqual(self.teacher.lesson_price_25, Decimal("28.00"))
        self.assertEqual(self.teacher.trial_price, Decimal("15.00"))
        self.assertEqual(self.teacher.lesson_duration_minutes, 50)
        self.assertEqual(self.teacher.trial_duration_minutes, 25)

    def test_invalid_when_lesson_price_25_exceeds_lesson_price(self):
        response = self.teacher_client.post(
            reverse("portfolio:teacher_settings_booking"),
            {
                "lesson_price": "30.00",
                "lesson_price_25": "35.00",
                "offers_trial": "",
                "trial_price": "",
                "instant_tutoring_enabled": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "cannot exceed")

    def test_invalid_when_lesson_price_25_negative(self):
        response = self.teacher_client.post(
            reverse("portfolio:teacher_settings_booking"),
            {
                "lesson_price": "30.00",
                "lesson_price_25": "-5.00",
                "offers_trial": "",
                "trial_price": "",
                "instant_tutoring_enabled": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "cannot be negative")

    def test_invalid_when_booking_configured_without_lesson_price_25(self):
        response = self.teacher_client.post(
            reverse("portfolio:teacher_settings_booking"),
            {
                "lesson_price": "30.00",
                "lesson_price_25": "",
                "offers_trial": "",
                "trial_price": "",
                "instant_tutoring_enabled": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "required")

    def test_invalid_when_booking_configured_with_zero_lesson_price_25(self):
        response = self.teacher_client.post(
            reverse("portfolio:teacher_settings_booking"),
            {
                "lesson_price": "30.00",
                "lesson_price_25": "0.00",
                "offers_trial": "",
                "trial_price": "",
                "instant_tutoring_enabled": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "greater than zero")

    def test_invalid_when_lesson_price_25_provided_without_50m_rate(self):
        response = self.teacher_client.post(
            reverse("portfolio:teacher_settings_booking"),
            {
                "lesson_price": "0.00",
                "lesson_price_25": "20.00",
                "offers_trial": "",
                "trial_price": "",
                "instant_tutoring_enabled": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "required")

    def test_negative_price_shows_form_error_not_500(self):
        response = self.teacher_client.post(
            reverse("portfolio:teacher_settings_booking"),
            {
                "lesson_price": "-5.00",
                "lesson_price_25": "",
                "offers_trial": "",
                "trial_price": "",
                "instant_tutoring_enabled": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "cannot be negative")

    def test_get_renders_fixed_duration_standards(self):
        response = self.teacher_client.get(
            reverse("portfolio:teacher_settings_booking")
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "25 min")
        self.assertContains(response, "50 min")
        self.assertNotContains(response, "id_lesson_duration_minutes")
        self.assertNotContains(response, "id_trial_duration_minutes")

    def test_booking_settings_renders_unified_820px_card_save_changes_cta_and_toast(
        self,
    ):
        get_res = self.teacher_client.get(reverse("portfolio:teacher_settings_booking"))
        self.assertEqual(get_res.status_code, 200)
        html = get_res.content.decode()
        self.assertIn("max-width: 820px", html)
        self.assertIn("Save Changes", html)
        self.assertNotIn("Save Settings", html)

        post_res = self.teacher_client.post(
            reverse("portfolio:teacher_settings_booking"),
            {
                "lesson_price": "50.00",
                "lesson_price_25": "28.00",
                "offers_trial": "on",
                "trial_price": "15.00",
                "instant_tutoring_enabled": "",
            },
            follow=True,
        )
        self.assertRedirects(post_res, reverse("portfolio:teacher_settings_booking"))
        post_html = post_res.content.decode()
        self.assertIn('id="settingsToastMessages"', post_html)
        self.assertIn("Booking settings updated.", post_html)


class TeacherProfileCompletionTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile

    def test_freshly_signed_up_teacher_is_incomplete(self):
        self.assertFalse(self.teacher.account_complete)
        self.assertFalse(self.teacher.portfolio_complete)
        self.assertFalse(self.teacher.booking_complete)

    def test_account_complete_requires_first_and_last_name(self):
        self.teacher_user.first_name = "Mary"
        self.teacher_user.last_name = "Smith"
        self.teacher_user.save()
        self.assertTrue(self.teacher.account_complete)

    def test_booking_complete_requires_both_rates_positive(self):
        # Setting only 50m price is incomplete
        self.teacher.lesson_price = Decimal("20.00")
        self.teacher.lesson_price_25 = None
        self.teacher.save()
        self.assertFalse(self.teacher.booking_complete)

        # Setting 25m price to 0 is incomplete
        self.teacher.lesson_price_25 = Decimal("0.00")
        self.teacher.save()
        self.assertFalse(self.teacher.booking_complete)

        # Setting only 25m price is incomplete
        self.teacher.lesson_price = Decimal("0.00")
        self.teacher.lesson_price_25 = Decimal("15.00")
        self.teacher.save()
        self.assertFalse(self.teacher.booking_complete)

        # Both positive prices makes booking complete
        self.teacher.lesson_price = Decimal("20.00")
        self.teacher.lesson_price_25 = Decimal("15.00")
        self.teacher.save()
        self.assertTrue(self.teacher.booking_complete)

    def test_portfolio_complete_requires_all_fields_and_one_contact_method(self):
        self.teacher.headline = "X"
        self.teacher.bio = "Y"
        self.teacher.teaching_philosophy = "Z"
        self.teacher.intro_video_url = "https://example.com"
        self.teacher.save()
        self.assertFalse(self.teacher.portfolio_complete)

        self.teacher.contact_email = "mary@example.com"
        self.teacher.save()
        self.assertFalse(self.teacher.portfolio_complete)

        from django.core.files.uploadedfile import SimpleUploadedFile

        self.teacher.hero_image = SimpleUploadedFile(
            "hero.jpg", b"fake-image-content", content_type="image/jpeg"
        )
        self.teacher.save()
        self.assertTrue(self.teacher.portfolio_complete)

        # Removing contact_email makes it incomplete, adding a ContactChannel restores it
        self.teacher.contact_email = ""
        self.teacher.save(update_fields=["contact_email"])
        self.assertFalse(self.teacher.portfolio_complete)

        ContactChannel.objects.create(
            teacher=self.teacher,
            platform=ContactChannel.Platform.LINE,
            value="mary_line",
            sort_order=0,
        )
        self.assertTrue(self.teacher.portfolio_complete)


class TeacherProfileMeetingLinkTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile

    def test_meeting_link_default_is_empty_string(self):
        self.assertEqual(self.teacher.meeting_link, "")

    def test_meeting_link_persists_valid_url(self):
        url = "https://meet.google.com/abc-defg-hij"
        self.teacher.meeting_link = url
        self.teacher.save()
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.meeting_link, url)

    def test_meeting_link_can_be_blank(self):
        self.teacher.meeting_link = ""
        self.teacher.save()
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.meeting_link, "")


class TeacherBookingSettingsFormMeetingLinkTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile

    def test_form_includes_meeting_link_with_placeholder_and_help_text(self):
        form = TeacherBookingSettingsForm(instance=self.teacher)
        self.assertIn("meeting_link", form.fields)
        field = form.fields["meeting_link"]
        self.assertFalse(field.required)
        self.assertTrue(bool(field.help_text))
        self.assertIn("placeholder", field.widget.attrs)
        self.assertTrue(bool(field.widget.attrs["placeholder"]))

        portfolio_form = TeacherPortfolioSettingsForm(instance=self.teacher)
        self.assertNotIn("meeting_link", portfolio_form.fields)

    def test_form_valid_with_valid_meeting_link(self):
        form = TeacherBookingSettingsForm(
            data={
                "meeting_link": "https://meet.google.com/xyz-abcd-efg",
                "lesson_price": "25.00",
                "lesson_price_25": "15.00",
                "offers_trial": "on",
                "trial_price": "10.00",
                "instant_tutoring_enabled": "",
            },
            instance=self.teacher,
        )
        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save()
        self.assertEqual(saved.meeting_link, "https://meet.google.com/xyz-abcd-efg")

    def test_form_valid_with_blank_meeting_link(self):
        self.teacher.meeting_link = "https://meet.google.com/existing"
        self.teacher.save()
        form = TeacherBookingSettingsForm(
            data={
                "meeting_link": "",
                "lesson_price": "25.00",
                "lesson_price_25": "15.00",
                "offers_trial": "",
                "trial_price": "",
                "instant_tutoring_enabled": "",
            },
            instance=self.teacher,
        )
        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save()
        self.assertEqual(saved.meeting_link, "")

    def test_form_invalid_with_malformed_meeting_link(self):
        form = TeacherBookingSettingsForm(
            data={
                "meeting_link": "not-a-valid-url",
                "lesson_price": "25.00",
                "lesson_price_25": "15.00",
                "offers_trial": "",
                "trial_price": "",
                "instant_tutoring_enabled": "",
            },
            instance=self.teacher,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("meeting_link", form.errors)


class TeacherBookingSettingsViewMeetingLinkTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile

    def _payload(self, **overrides):
        data = {
            "meeting_link": "",
            "lesson_price": "30.00",
            "lesson_price_25": "18.00",
            "offers_trial": "on",
            "trial_price": "15.00",
            "instant_tutoring_enabled": "",
        }
        data.update(overrides)
        return data

    def test_get_booking_settings_renders_meeting_link_field(self):
        self.teacher.meeting_link = "https://meet.google.com/room-123"
        self.teacher.save()
        response = self.teacher_client.get(
            reverse("portfolio:teacher_settings_booking")
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="meeting_link"')
        self.assertContains(response, "https://meet.google.com/room-123")
        # Check that help text and placeholder are rendered
        self.assertContains(response, "placeholder=")

    def test_portfolio_settings_does_not_render_meeting_link_field(self):
        response = self.teacher_client.get(
            reverse("portfolio:teacher_settings_portfolio")
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="meeting_link"')

    def test_post_booking_settings_updates_meeting_link(self):
        url = "https://zoom.us/j/1234567890"
        response = self.teacher_client.post(
            reverse("portfolio:teacher_settings_booking"),
            self._payload(meeting_link=url),
        )
        self.assertEqual(response.status_code, 302)
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.meeting_link, url)

    def test_post_booking_settings_clears_meeting_link(self):
        self.teacher.meeting_link = "https://zoom.us/j/1234567890"
        self.teacher.save()
        response = self.teacher_client.post(
            reverse("portfolio:teacher_settings_booking"),
            self._payload(meeting_link=""),
        )
        self.assertEqual(response.status_code, 302)
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.meeting_link, "")

    def test_post_booking_settings_invalid_url_shows_error(self):
        response = self.teacher_client.post(
            reverse("portfolio:teacher_settings_booking"),
            self._payload(meeting_link="invalid-url"),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter a valid URL")

    def test_teacher_settings_header_renders_view_public_page_link_across_tabs(self):
        landing_url = reverse("portfolio:landing_page")
        for url_name in (
            "portfolio:teacher_settings_account",
            "portfolio:teacher_settings_portfolio",
            "portfolio:teacher_settings_booking",
        ):
            with self.subTest(url_name=url_name):
                response = self.teacher_client.get(reverse(url_name))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "View Public Page ↗")
                self.assertContains(response, f'href="{landing_url}"')


class TeacherIntroVideoAspectSettingsTests(RoleTestCase):
    """Ensure intro_video_aspect field persists via Portfolio Settings safely."""

    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile

    def test_teacher_profile_intro_video_aspect_defaults_to_auto(self):
        self.assertEqual(
            self.teacher.intro_video_aspect,
            self.teacher.VideoAspect.AUTO,
        )

    def test_portfolio_settings_renders_intro_video_aspect_selector(self):
        response = self.teacher_client.get(
            reverse("portfolio:teacher_settings_portfolio")
        )
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('name="intro_video_aspect"', html)
        self.assertIn('value="auto"', html)
        self.assertIn('value="landscape"', html)
        self.assertIn('value="portrait"', html)

    def test_portfolio_settings_post_updates_intro_video_aspect(self):
        for aspect in (
            self.teacher.VideoAspect.PORTRAIT,
            self.teacher.VideoAspect.LANDSCAPE,
            self.teacher.VideoAspect.AUTO,
        ):
            with self.subTest(aspect=aspect):
                response = self.teacher_client.post(
                    reverse("portfolio:teacher_settings_portfolio"),
                    {
                        "headline": "Updated headline",
                        "bio": "Updated bio",
                        "teaching_philosophy": "Updated philosophy",
                        "intro_video_url": "https://www.youtube.com/shorts/dQw4w9WgXcQ",
                        "intro_video_aspect": aspect,
                        "contact_email": "mary@example.com",
                    },
                )
                self.assertEqual(response.status_code, 302)
                self.teacher.refresh_from_db()
                self.assertEqual(self.teacher.intro_video_aspect, aspect)

    def test_portfolio_settings_post_without_intro_video_aspect_preserves_existing(
        self,
    ):
        self.teacher.intro_video_aspect = self.teacher.VideoAspect.PORTRAIT
        self.teacher.save(update_fields=["intro_video_aspect"])

        response = self.teacher_client.post(
            reverse("portfolio:teacher_settings_portfolio"),
            {
                "headline": "Backwards compat headline",
                "bio": "Backwards compat bio",
                "teaching_philosophy": "Backwards compat philosophy",
                "contact_email": "mary@example.com",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.teacher.refresh_from_db()
        self.assertEqual(
            self.teacher.intro_video_aspect,
            self.teacher.VideoAspect.PORTRAIT,
        )

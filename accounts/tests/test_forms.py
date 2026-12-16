from django.test import TestCase

from accounts.forms import (
    StudentProfileSettingsForm,
    StudentSignUpForm,
    TeacherSignUpForm,
)
from accounts.models import User
from portfolio.forms import TeacherAccountSettingsForm


class SignUpFormEmailTests(TestCase):
    password = "TestingPass123!@#"

    def test_student_signup_form_normalizes_email(self):
        form_data = {
            "first_name": "New",
            "last_name": "Student",
            "email": "Student@Example.COM",
            "password1": self.password,
        }
        form = StudentSignUpForm(data=form_data)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["email"], "student@example.com")
        user = form.save()
        self.assertEqual(user.email, "student@example.com")
        self.assertEqual(user.username, "new_student")

    def test_student_signup_form_rejects_duplicate_email_case_insensitively(self):
        User.objects.create_user(
            username="existinguser",
            password=self.password,
            email="existing@example.com",
        )
        form_data = {
            "first_name": "New",
            "email": "EXISTING@EXAMPLE.COM",
            "password1": self.password,
        }
        form = StudentSignUpForm(data=form_data)
        self.assertFalse(form.is_valid())
        self.assertIn("email", form.errors)
        self.assertEqual(
            form.errors["email"],
            ["A user with that email already exists."],
        )

    def test_teacher_signup_form_normalizes_email(self):
        form_data = {
            "username": "newteacher",
            "email": "Teacher@Example.COM",
            "password1": self.password,
            "password2": self.password,
        }
        form = TeacherSignUpForm(data=form_data)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["email"], "teacher@example.com")
        user = form.save()
        self.assertEqual(user.email, "teacher@example.com")

    def test_teacher_signup_form_rejects_duplicate_email_case_insensitively(self):
        User.objects.create_user(
            username="existinguser",
            password=self.password,
            email="teacher@example.com",
        )
        form_data = {
            "username": "newteacher",
            "email": "TEACHER@EXAMPLE.COM",
            "password1": self.password,
            "password2": self.password,
        }
        form = TeacherSignUpForm(data=form_data)
        self.assertFalse(form.is_valid())
        self.assertIn("email", form.errors)
        self.assertEqual(
            form.errors["email"],
            ["A user with that email already exists."],
        )

    def test_signup_form_allows_same_email_for_existing_instance(self):
        user = User.objects.create_user(
            username="selfuser",
            password=self.password,
            email="self@example.com",
        )
        form_data = {
            "first_name": "Self",
            "email": "SELF@EXAMPLE.COM",
            "password1": self.password,
        }
        form = StudentSignUpForm(data=form_data, instance=user)
        form.full_clean()
        self.assertNotIn("email", form.errors)

    def test_signup_form_rejects_email_claimed_as_pending_email_by_another_user(self):
        User.objects.create_user(
            username="pendinguser",
            password=self.password,
            email="active@example.com",
            pending_email="pending_claimed@example.com",
        )
        form_data = {
            "first_name": "New",
            "email": "PENDING_CLAIMED@EXAMPLE.COM",
            "password1": self.password,
        }
        form = StudentSignUpForm(data=form_data)
        self.assertFalse(form.is_valid())
        self.assertIn("email", form.errors)
        self.assertEqual(
            form.errors["email"],
            ["A user with that email already exists."],
        )


class ProfileSettingsFormEmailTests(TestCase):
    password = "TestingPass123!@#"

    def setUp(self):
        self.user = User.objects.create_user(
            username="student1",
            email="student1@example.com",
            password=self.password,
            role=User.Role.STUDENT,
        )
        self.other_user = User.objects.create_user(
            username="student2",
            email="student2@example.com",
            pending_email="pending_other@example.com",
            password=self.password,
            role=User.Role.STUDENT,
        )
        self.teacher_user = User.objects.create_user(
            username="teacher1",
            email="teacher1@example.com",
            password=self.password,
            role=User.Role.TEACHER,
        )

    def test_student_profile_settings_form_initial_email(self):
        form = StudentProfileSettingsForm(user=self.user)
        self.assertEqual(form.fields["email"].initial, "student1@example.com")

    def test_student_profile_settings_form_rejects_duplicate_active_email(self):
        form_data = {
            "email": "STUDENT2@EXAMPLE.COM",
            "timezone": "UTC",
        }
        form = StudentProfileSettingsForm(data=form_data, user=self.user)
        self.assertFalse(form.is_valid())
        self.assertIn("email", form.errors)
        self.assertEqual(
            form.errors["email"],
            ["A user with that email already exists."],
        )

    def test_student_profile_settings_form_rejects_duplicate_pending_email(self):
        form_data = {
            "email": "PENDING_OTHER@EXAMPLE.COM",
            "timezone": "UTC",
        }
        form = StudentProfileSettingsForm(data=form_data, user=self.user)
        self.assertFalse(form.is_valid())
        self.assertIn("email", form.errors)
        self.assertEqual(
            form.errors["email"],
            ["A user with that email already exists."],
        )

    def test_student_profile_settings_form_allows_own_current_email(self):
        form_data = {
            "email": "STUDENT1@EXAMPLE.COM",
            "timezone": "UTC",
        }
        form = StudentProfileSettingsForm(data=form_data, user=self.user)
        self.assertTrue(form.is_valid(), form.errors)
        email_changed = form.save()
        self.assertFalse(email_changed)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "student1@example.com")
        self.assertIsNone(self.user.pending_email)

    def test_student_profile_settings_form_sets_pending_email_without_changing_active_email(
        self,
    ):
        form_data = {
            "email": "brandnew@example.com",
            "timezone": "UTC",
        }
        form = StudentProfileSettingsForm(data=form_data, user=self.user)
        self.assertTrue(form.is_valid(), form.errors)
        email_changed = form.save()
        self.assertTrue(email_changed)
        self.user.refresh_from_db()
        # Active email remains unchanged!
        self.assertEqual(self.user.email, "student1@example.com")
        # Pending email holds the new address
        self.assertEqual(self.user.pending_email, "brandnew@example.com")

    def test_teacher_account_settings_form_initial_email(self):
        form = TeacherAccountSettingsForm(user=self.teacher_user)
        self.assertEqual(form.fields["email"].initial, "teacher1@example.com")

    def test_teacher_account_settings_form_rejects_duplicate_active_and_pending_email(
        self,
    ):
        # Test active email collision
        form_data = {
            "username": "teacher1",
            "email": "STUDENT2@EXAMPLE.COM",
            "first_name": "Teacher",
            "last_name": "One",
            "timezone": "UTC",
        }
        form = TeacherAccountSettingsForm(data=form_data, user=self.teacher_user)
        self.assertFalse(form.is_valid())
        self.assertIn("email", form.errors)

        # Test pending email collision
        form_data["email"] = "PENDING_OTHER@EXAMPLE.COM"
        form = TeacherAccountSettingsForm(data=form_data, user=self.teacher_user)
        self.assertFalse(form.is_valid())
        self.assertIn("email", form.errors)

    def test_teacher_account_settings_form_sets_pending_email_without_changing_active_email(
        self,
    ):
        form_data = {
            "username": "teacher1",
            "email": "newteacher@example.com",
            "first_name": "Teacher",
            "last_name": "One",
            "timezone": "UTC",
        }
        form = TeacherAccountSettingsForm(data=form_data, user=self.teacher_user)
        self.assertTrue(form.is_valid(), form.errors)
        email_changed = form.save()
        self.assertTrue(email_changed)
        self.teacher_user.refresh_from_db()
        self.assertEqual(self.teacher_user.email, "teacher1@example.com")
        self.assertEqual(self.teacher_user.pending_email, "newteacher@example.com")


class TimezoneAndUsernameHelperTests(TestCase):
    def test_normalize_timezone_name_maps_legacy_browser_aliases(self):
        from accounts.utils import normalize_timezone_name

        cases = {
            "Asia/Saigon": "Asia/Ho_Chi_Minh",
            "Asia/Calcutta": "Asia/Kolkata",
            "Asia/Katmandu": "Asia/Kathmandu",
            "Asia/Rangoon": "Asia/Yangon",
            "Europe/Kiev": "Europe/Kyiv",
            "America/Buenos_Aires": "America/Argentina/Buenos_Aires",
            "US/Eastern": "America/New_York",
            "Etc/UTC": "UTC",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(normalize_timezone_name(raw), expected)

    def test_normalize_timezone_name_preserves_canonical_and_falls_back_safely(self):
        from accounts.utils import normalize_timezone_name

        self.assertEqual(normalize_timezone_name("  Asia/Tokyo  "), "Asia/Tokyo")
        self.assertEqual(normalize_timezone_name("UTC"), "UTC")
        self.assertEqual(normalize_timezone_name(""), "UTC")
        self.assertEqual(normalize_timezone_name(None), "UTC")
        self.assertEqual(normalize_timezone_name("Mars/Olympus"), "UTC")

    def test_generate_unique_student_username_formats_cleanly_and_handles_collisions(
        self,
    ):
        from accounts.utils import generate_unique_student_username

        self.assertEqual(
            generate_unique_student_username("Sara", "Ahmadi", "sara@example.com"),
            "sara_ahmadi",
        )
        self.assertEqual(
            generate_unique_student_username("Sara", "", "sara@example.com"),
            "sara",
        )
        self.assertEqual(
            generate_unique_student_username("سارا", "احمدی", "sara.dev+1@example.com"),
            "sara_dev_1",
        )
        self.assertEqual(
            generate_unique_student_username("سارا", "", "تست@example.com"),
            "student",
        )

        User.objects.create_user(username="Sara_Ahmadi", password="Password123!")
        User.objects.create_user(username="sara_ahmadi_2", password="Password123!")
        generated = generate_unique_student_username(
            "Sara", "Ahmadi", "other@example.com"
        )
        self.assertEqual(generated, "sara_ahmadi_3")

        long_name = "Alexandria" * 10
        long_username = generate_unique_student_username(
            long_name, "Montgomery" * 10, "a@example.com"
        )
        self.assertLessEqual(len(long_username), 40)
        self.assertRegex(long_username, r"^[a-z0-9_]+$")


class StreamlinedStudentSignUpFormTests(TestCase):
    def test_student_signup_form_exposes_only_streamlined_fields(self):
        from accounts.forms import TeacherSignUpForm

        form = StudentSignUpForm()
        self.assertEqual(
            list(form.fields.keys()),
            ["first_name", "last_name", "email", "password1", "timezone"],
        )
        self.assertTrue(form.fields["first_name"].required)
        self.assertFalse(form.fields["last_name"].required)
        self.assertTrue(form.fields["email"].required)
        self.assertTrue(form.fields["password1"].required)
        self.assertFalse(form.fields["timezone"].required)
        self.assertNotIn("username", form.fields)
        self.assertNotIn("password2", form.fields)

        teacher_form = TeacherSignUpForm()
        self.assertIn("username", teacher_form.fields)
        self.assertIn("password2", teacher_form.fields)

    def test_student_signup_form_requires_first_name_and_validates_password_strength(
        self,
    ):
        form = StudentSignUpForm(
            data={
                "first_name": "   ",
                "email": "blankname@example.com",
                "password1": "12345678",
                "timezone": "UTC",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("first_name", form.errors)
        self.assertIn("password1", form.errors)

    def test_student_signup_form_generates_unique_username_and_saves_profile(self):
        form1 = StudentSignUpForm(
            data={
                "first_name": "  Sara ",
                "last_name": " Ahmadi ",
                "email": "SARA@EXAMPLE.COM",
                "password1": "StrongPass123!",
                "timezone": "Asia/Saigon",
            }
        )
        self.assertTrue(form1.is_valid(), form1.errors)
        user1 = form1.save()
        self.assertEqual(user1.role, User.Role.STUDENT)
        self.assertEqual(user1.first_name, "Sara")
        self.assertEqual(user1.last_name, "Ahmadi")
        self.assertEqual(user1.email, "sara@example.com")
        self.assertEqual(user1.username, "sara_ahmadi")
        self.assertEqual(user1.timezone, "Asia/Ho_Chi_Minh")
        self.assertTrue(user1.check_password("StrongPass123!"))
        self.assertTrue(hasattr(user1, "student_profile"))

        form2 = StudentSignUpForm(
            data={
                "first_name": "Sara",
                "last_name": "Ahmadi",
                "email": "sara2@example.com",
                "password1": "StrongPass123!",
                "timezone": "UTC",
            }
        )
        self.assertTrue(form2.is_valid(), form2.errors)
        user2 = form2.save()
        self.assertEqual(user2.username, "sara_ahmadi_2")

    def test_student_signup_form_allows_optional_last_name_and_unrecognized_timezone_fallback(
        self,
    ):
        form = StudentSignUpForm(
            data={
                "first_name": "Mina",
                "email": "mina@example.com",
                "password1": "StrongPass123!",
                "timezone": "Mars/Olympus",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        user = form.save()
        self.assertEqual(user.first_name, "Mina")
        self.assertEqual(user.last_name, "")
        self.assertEqual(user.username, "mina")
        self.assertEqual(user.timezone, "UTC")


class EmailOrUsernameAuthFormTests(TestCase):
    def setUp(self):
        self.password = "StrongPass123!"
        self.student = User.objects.create_user(
            username="sara_login",
            email="sara.login@example.com",
            password=self.password,
            role=User.Role.STUDENT,
        )
        self.teacher = User.objects.create_user(
            username="teacher_login",
            email="teacher.login@example.com",
            password=self.password,
            role=User.Role.TEACHER,
        )
        self.blank_email_user = User.objects.create_user(
            username="legacy_no_email",
            email="",
            password=self.password,
            role=User.Role.STUDENT,
        )

    def test_auth_form_label_placeholder_and_max_length(self):
        from accounts.forms import StyledAuthenticationForm

        form = StyledAuthenticationForm()
        self.assertEqual(form.fields["username"].label, "Email or Username")
        self.assertGreaterEqual(form.fields["username"].max_length, 254)
        self.assertEqual(
            form.fields["username"].widget.attrs.get("placeholder"),
            "Enter your email or username",
        )

    def test_authenticates_student_and_teacher_with_case_insensitive_email_and_username(
        self,
    ):
        from accounts.forms import StyledAuthenticationForm

        for identifier, expected_user in [
            ("  Sara.Login@Example.COM  ", self.student),
            ("sara_login", self.student),
            ("TEACHER.LOGIN@EXAMPLE.COM", self.teacher),
            ("teacher_login", self.teacher),
        ]:
            with self.subTest(identifier=identifier):
                form = StyledAuthenticationForm(
                    data={"username": identifier, "password": self.password}
                )
                self.assertTrue(form.is_valid(), form.errors)
                self.assertEqual(form.get_user(), expected_user)

    def test_does_not_match_blank_email_user_on_whitespace_input(self):
        from accounts.forms import StyledAuthenticationForm

        form = StyledAuthenticationForm(
            data={"username": "   ", "password": self.password}
        )
        self.assertFalse(form.is_valid())
        self.assertIsNone(form.get_user())

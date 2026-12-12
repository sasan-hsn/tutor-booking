from django.contrib.auth import get_user_model
from django.urls import reverse

from accounts.tests.base import RoleTestCase
from payments.forms import (
    AssignCryptoDepositForm,
    ManualCryptoCreditForm,
    ManualTopUpForm,
)

User = get_user_model()


class TeacherFinanceStudentPickerTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.student_user.first_name = "Alice"
        self.student_user.last_name = "Walker"
        self.student_user.email = "alice.walker@example.com"
        self.student_user.save(update_fields=["first_name", "last_name", "email"])

        self.staff_student = User.objects.create_user(
            username="staff_student",
            email="staff.student@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_staff=True,
        )
        self.superuser_student = User.objects.create_user(
            username="super_student",
            email="super.student@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_superuser=True,
        )
        self.inactive_student = User.objects.create_user(
            username="inactive_student",
            email="inactive.student@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_active=False,
        )

    def test_finance_forms_exclude_staff_superuser_and_inactive_accounts(self):
        for form_cls in (
            ManualTopUpForm,
            AssignCryptoDepositForm,
            ManualCryptoCreditForm,
        ):
            qs_ids = set(
                form_cls().fields["student"].queryset.values_list("id", flat=True)
            )
            self.assertIn(self.student_user.id, qs_ids)
            self.assertNotIn(self.staff_student.id, qs_ids)
            self.assertNotIn(self.superuser_student.id, qs_ids)
            self.assertNotIn(self.inactive_student.id, qs_ids)

    def test_finance_dashboard_renders_student_picker_attributes_and_search_metadata(
        self,
    ):
        response = self.teacher_client.get(reverse("payments:teacher_finance"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "js/student_picker.js")
        self.assertContains(response, 'id="manualTopupStudent"')
        self.assertContains(response, 'id="assignCryptoStudent"')
        self.assertContains(response, 'id="manualCryptoCreditStudent"')
        self.assertContains(response, 'data-student-picker="single"', count=3)
        self.assertContains(response, "alice.walker@example.com")
        self.assertContains(response, 'data-search="')
        self.assertNotContains(response, "staff.student@example.com")
        self.assertNotContains(response, "super.student@example.com")
        self.assertNotContains(response, "inactive.student@example.com")

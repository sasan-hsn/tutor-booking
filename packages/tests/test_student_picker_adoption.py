from decimal import Decimal

from django.contrib.auth import get_user_model
from django.urls import reverse

from accounts.models import Tenant
from accounts.tests.base import RoleTestCase
from packages.forms import CustomPackageOfferForm
from packages.models import PackageOffer, StudentPackage

User = get_user_model()


class TeacherPackagesStudentPickerTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.student_user.first_name = "Clara"
        self.student_user.last_name = "Oswald"
        self.student_user.email = "clara.oswald@example.com"
        self.student_user.save(update_fields=["first_name", "last_name", "email"])

        self.staff_student = User.objects.create_user(
            username="pkg_staff_student",
            email="pkg.staff@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_staff=True,
        )
        self.superuser_student = User.objects.create_user(
            username="pkg_super_student",
            email="pkg.super@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_superuser=True,
        )

        self.offer = PackageOffer.objects.filter(tenant=self.tenant).first()
        for user in (self.student_user, self.staff_student, self.superuser_student):
            StudentPackage.objects.create(
                tenant=self.tenant,
                teacher=self.teacher,
                student=user,
                source_offer=self.offer,
                title=self.offer.title,
                duration_minutes=self.offer.duration_minutes,
                total_credits=self.offer.lesson_count,
                total_paid=Decimal("50.00"),
                regular_unit_price_snapshot=Decimal("10.00"),
                currency="USD",
            )

    def test_custom_offer_form_and_filter_students_exclude_staff_and_superusers(self):
        form = CustomPackageOfferForm(tenant=self.tenant, teacher=self.teacher)
        eligible_ids = set(
            form.fields["eligible_students"].queryset.values_list("id", flat=True)
        )
        self.assertIn(self.student_user.id, eligible_ids)
        self.assertNotIn(self.staff_student.id, eligible_ids)
        self.assertNotIn(self.superuser_student.id, eligible_ids)

        response = self.teacher_client.get(reverse("packages:teacher_packages"))
        self.assertEqual(response.status_code, 200)
        filter_ids = set(
            response.context["filter_students"].values_list("id", flat=True)
        )
        self.assertIn(self.student_user.id, filter_ids)
        self.assertNotIn(self.staff_student.id, filter_ids)
        self.assertNotIn(self.superuser_student.id, filter_ids)

    def test_teacher_packages_renders_student_picker_and_search_metadata(self):
        response = self.teacher_client.get(reverse("packages:teacher_packages"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "js/student_picker.js")
        self.assertContains(response, 'id="filterStudentSelect"')
        self.assertContains(response, 'data-student-picker="single"')
        self.assertContains(response, 'data-student-picker="multi"')
        self.assertContains(response, "clara.oswald@example.com")
        self.assertContains(response, 'data-search="')
        self.assertNotContains(response, "pkg.staff@example.com")
        self.assertNotContains(response, "pkg.super@example.com")

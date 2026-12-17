from decimal import Decimal

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class SeedStandardPackageOffersMigrationTests(TransactionTestCase):
    migrate_from = [
        ("packages", "0001_initial"),
        ("portfolio", "0011_teacherprofile_lesson_price_25"),
    ]
    migrate_to = [
        ("packages", "0002_seed_standard_package_offers"),
        ("portfolio", "0011_teacherprofile_lesson_price_25"),
    ]

    def setUp(self):
        super().setUp()
        self.executor = MigrationExecutor(connection)
        self.executor.migrate(self.migrate_from)
        old_apps = self.executor.loader.project_state(self.migrate_from).apps

        OldUser = old_apps.get_model("accounts", "User")
        OldTeacherProfile = old_apps.get_model("portfolio", "TeacherProfile")
        OldTenant = old_apps.get_model("accounts", "Tenant")
        OldPackageOffer = old_apps.get_model("packages", "PackageOffer")

        teacher_user = OldUser.objects.create_user(
            username="mig_seed_teacher",
            email="mig_seed_teacher@example.com",
            password="testpassword123",
            role="teacher",
        )
        self.teacher, _ = OldTeacherProfile.objects.get_or_create(user=teacher_user)
        self.tenant, _ = OldTenant.objects.get_or_create(
            teacher_profile=self.teacher,
            defaults={"name": "Mig Teacher", "default_currency": "USD"},
        )
        # Ensure zero offers exist before 0002 runs
        OldPackageOffer.objects.filter(tenant=self.tenant).delete()

        # Pre-seed one custom-edited STANDARD tier to verify migration preserves it
        OldPackageOffer.objects.create(
            tenant=self.tenant,
            teacher=self.teacher,
            title="Custom 5-Pack",
            offer_kind="STANDARD",
            lesson_format="ONE_ON_ONE",
            duration_minutes=50,
            lesson_count=5,
            pricing_mode="DISCOUNT_PERCENT",
            discount_percent=Decimal("15.00"),
            validity_days=60,
            visibility="PUBLIC",
            is_active=True,
        )

        self.executor.loader.build_graph()
        self.executor.migrate(self.migrate_to)
        self.new_apps = self.executor.loader.project_state(self.migrate_to).apps

    def tearDown(self):
        self.executor.loader.build_graph()
        self.executor.migrate(self.executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_migration_seeds_missing_standard_tiers_and_preserves_existing(self):
        NewPackageOffer = self.new_apps.get_model("packages", "PackageOffer")
        offers = list(
            NewPackageOffer.objects.filter(
                tenant_id=self.tenant.id,
                offer_kind="STANDARD",
            ).order_by("duration_minutes", "lesson_count")
        )
        self.assertEqual(len(offers), 4)
        tiers = {
            (o.duration_minutes, o.lesson_count): (o.discount_percent, o.validity_days)
            for o in offers
        }
        self.assertEqual(tiers[(50, 5)], (Decimal("15.00"), 60))
        self.assertEqual(tiers[(50, 10)], (Decimal("10.00"), 180))
        self.assertEqual(tiers[(25, 10)], (Decimal("5.00"), 90))
        self.assertEqual(tiers[(25, 20)], (Decimal("10.00"), 180))

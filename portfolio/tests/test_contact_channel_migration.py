from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class ContactChannelMigrationTests(TransactionTestCase):
    migrate_from = [
        ("portfolio", "0012_teacherprofile_intro_video_aspect"),
        ("accounts", "0009_termsacceptance_user_agent"),
    ]
    migrate_to = [
        ("portfolio", "0015_remove_legacy_social_fields"),
        ("accounts", "0009_termsacceptance_user_agent"),
    ]

    def setUp(self):
        super().setUp()
        self.executor = MigrationExecutor(connection)
        self.executor.migrate(self.migrate_from)
        old_apps = self.executor.loader.project_state(self.migrate_from).apps
        OldUser = old_apps.get_model("accounts", "User")
        OldTeacherProfile = old_apps.get_model("portfolio", "TeacherProfile")

        self.user_handles = OldUser.objects.create(
            username="teacher_handles",
            email="handles@example.com",
            role="teacher",
            timezone="UTC",
        )
        self.profile_handles = OldTeacherProfile.objects.create(
            user=self.user_handles,
            whatsapp_number="+1 (555) 123-4567",
            telegram_username="@mary_tg",
            instagram_username="mary_ig",
        )

        self.user_urls_and_blanks = OldUser.objects.create(
            username="teacher_urls",
            email="urls@example.com",
            role="teacher",
            timezone="UTC",
        )
        self.profile_urls_and_blanks = OldTeacherProfile.objects.create(
            user=self.user_urls_and_blanks,
            whatsapp_number="   ",
            telegram_username="https://t.me/url_tg",
            instagram_username="https://instagram.com/url_ig",
        )

        self.user_empty = OldUser.objects.create(
            username="teacher_empty",
            email="empty@example.com",
            role="teacher",
            timezone="UTC",
        )
        self.profile_empty = OldTeacherProfile.objects.create(
            user=self.user_empty,
            whatsapp_number="",
            telegram_username="  \t ",
            instagram_username="",
        )

        self.executor.loader.build_graph()
        self.executor.migrate(self.migrate_to)
        self.new_apps = self.executor.loader.project_state(self.migrate_to).apps

    def tearDown(self):
        self.executor.loader.build_graph()
        self.executor.migrate(self.executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_forward_migration_preserves_order_handles_urls_and_skips_blanks(self):
        NewTeacherProfile = self.new_apps.get_model("portfolio", "TeacherProfile")
        NewContactChannel = self.new_apps.get_model("portfolio", "ContactChannel")

        self.assertFalse(hasattr(NewTeacherProfile, "whatsapp_number"))
        self.assertFalse(hasattr(NewTeacherProfile, "telegram_username"))
        self.assertFalse(hasattr(NewTeacherProfile, "instagram_username"))

        handles_channels = list(
            NewContactChannel.objects.filter(
                teacher_id=self.profile_handles.id
            ).order_by("sort_order", "id")
        )
        self.assertEqual(
            [(c.platform, c.value, c.sort_order) for c in handles_channels],
            [
                ("whatsapp", "+1 (555) 123-4567", 0),
                ("telegram", "mary_tg", 1),
                ("instagram", "mary_ig", 2),
            ],
        )

        urls_channels = list(
            NewContactChannel.objects.filter(
                teacher_id=self.profile_urls_and_blanks.id
            ).order_by("sort_order", "id")
        )
        self.assertEqual(
            [(c.platform, c.value, c.sort_order) for c in urls_channels],
            [
                ("telegram", "https://t.me/url_tg", 0),
                ("instagram", "https://instagram.com/url_ig", 1),
            ],
        )

        empty_channels = NewContactChannel.objects.filter(
            teacher_id=self.profile_empty.id
        )
        self.assertEqual(empty_channels.count(), 0)

    def test_reverse_migration_restores_legacy_fields(self):
        self.executor.loader.build_graph()
        self.executor.migrate(self.migrate_from)
        reverted_apps = self.executor.loader.project_state(self.migrate_from).apps
        RevertedTeacherProfile = reverted_apps.get_model("portfolio", "TeacherProfile")

        p1 = RevertedTeacherProfile.objects.get(id=self.profile_handles.id)
        self.assertEqual(p1.whatsapp_number, "+1 (555) 123-4567")
        self.assertEqual(p1.telegram_username, "mary_tg")
        self.assertEqual(p1.instagram_username, "mary_ig")

        p2 = RevertedTeacherProfile.objects.get(id=self.profile_urls_and_blanks.id)
        self.assertEqual(p2.whatsapp_number, "")
        self.assertEqual(p2.telegram_username, "url_tg")
        self.assertEqual(p2.instagram_username, "url_ig")

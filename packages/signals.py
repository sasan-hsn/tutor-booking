from django.db.models.signals import post_save
from django.dispatch import receiver

from accounts.models import Tenant
from portfolio.models import TeacherProfile


@receiver(post_save, sender=TeacherProfile)
def seed_standard_offers_for_teacher(sender, instance, created, **kwargs):
    from packages.services import seed_standard_package_offers

    seed_standard_package_offers(instance)


@receiver(post_save, sender=Tenant)
def seed_standard_offers_for_tenant(sender, instance, created, **kwargs):
    if not instance.teacher_profile_id:
        return

    from packages.services import seed_standard_package_offers

    seed_standard_package_offers(instance.teacher_profile)

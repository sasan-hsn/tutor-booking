from django.contrib import admin

from tutor_booking.admin import ReadOnlyModelAdmin

from .models import PackageOffer, StudentPackage, StudentPackageExpiryLog


@admin.register(PackageOffer)
class PackageOfferAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "tenant",
        "teacher",
        "title",
        "offer_kind",
        "duration_minutes",
        "lesson_count",
        "pricing_mode",
        "visibility",
        "is_active",
        "sort_order",
    )
    list_filter = (
        "offer_kind",
        "duration_minutes",
        "pricing_mode",
        "visibility",
        "is_active",
    )
    search_fields = ("title", "tenant__name", "teacher__user__username")
    filter_horizontal = ("eligible_students",)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StudentPackage)
class StudentPackageAdmin(ReadOnlyModelAdmin):
    list_display = (
        "id",
        "tenant",
        "student",
        "teacher",
        "title",
        "duration_minutes",
        "total_credits",
        "used_credits",
        "reserved_credits",
        "total_paid",
        "status",
        "expires_at",
        "purchased_at",
    )
    list_filter = ("status", "duration_minutes", "currency")
    search_fields = (
        "title",
        "student__username",
        "student__email",
        "tenant__name",
    )


@admin.register(StudentPackageExpiryLog)
class StudentPackageExpiryLogAdmin(ReadOnlyModelAdmin):
    list_display = (
        "id",
        "package",
        "actor",
        "previous_expires_at",
        "new_expires_at",
        "reason",
        "created_at",
    )
    search_fields = ("package__title", "actor__username", "reason")

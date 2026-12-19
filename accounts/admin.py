from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.core.exceptions import ValidationError

from tutor_booking.admin import ReadOnlyModelAdmin

from .models import SocialAccount, StudentProfile, Tenant, TermsAcceptance, User
from .services import deactivate_and_anonymize_user, format_validation_error


class UserAdmin(BaseUserAdmin):
    fieldsets = BaseUserAdmin.fieldsets + (("Role", {"fields": ("role",)}),)
    list_display = BaseUserAdmin.list_display + ("role",)
    actions = ["deactivate_and_anonymize_selected"]

    def has_delete_permission(self, request, obj=None):
        return False

    def get_actions(self, request):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    @admin.action(description="Deactivate and anonymize selected user accounts")
    def deactivate_and_anonymize_selected(self, request, queryset):
        deactivated_count = 0
        for target_user in queryset:
            try:
                deactivate_and_anonymize_user(target_user, admin_user=request.user)
                deactivated_count += 1
            except ValidationError as exc:
                self.message_user(
                    request,
                    f"User #{target_user.pk}: {format_validation_error(exc)}",
                    level=messages.ERROR,
                )
        if deactivated_count:
            self.message_user(
                request,
                f"Successfully deactivated and anonymized {deactivated_count} user(s).",
                level=messages.SUCCESS,
            )


admin.site.register(User, UserAdmin)
admin.site.register(StudentProfile)
admin.site.register(SocialAccount, ReadOnlyModelAdmin)
admin.site.register(Tenant, ReadOnlyModelAdmin)
admin.site.register(TermsAcceptance, ReadOnlyModelAdmin)

from django.contrib import admin

from .models import Certificate, FunnelEvent, TeacherProfile


class CertificateInline(admin.TabularInline):
    model = Certificate
    extra = 1


class TeacherProfileAdmin(admin.ModelAdmin):
    inlines = [CertificateInline]


class FunnelEventAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "event_name",
        "visitor_id",
        "user",
        "utm_source",
        "referrer_domain",
    )
    list_filter = ("event_name", "created_at", "utm_source", "referrer_domain")
    date_hierarchy = "created_at"
    search_fields = (
        "visitor_id",
        "user__email",
        "user__username",
        "utm_source",
        "referrer_domain",
    )
    list_select_related = ("user", "tenant")
    ordering = ("-created_at", "-id")
    readonly_fields = (
        "tenant",
        "event_name",
        "visitor_id",
        "user",
        "utm_source",
        "referrer_domain",
        "metadata",
        "created_at",
        "event_date",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


admin.site.register(TeacherProfile, TeacherProfileAdmin)
admin.site.register(FunnelEvent, FunnelEventAdmin)

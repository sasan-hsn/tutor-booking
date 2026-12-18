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
    list_filter = ("event_name", "created_at")
    search_fields = ("visitor_id", "utm_source", "referrer_domain")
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


admin.site.register(TeacherProfile, TeacherProfileAdmin)
admin.site.register(FunnelEvent, FunnelEventAdmin)

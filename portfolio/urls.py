from django.urls import path

from . import views

app_name = "portfolio"

urlpatterns = [
    path("", views.landing_page, name="landing_page"),
    path("book/", views.availability_preview, name="availability_preview"),
    path(
        "book/week/",
        views.availability_preview_week_ajax,
        name="availability_preview_week_ajax",
    ),
    path("guide/", views.visual_guide, name="visual_guide"),
    path("terms/", views.terms_of_service, name="terms_of_service"),
    path("privacy/", views.privacy_policy, name="privacy_policy"),
    path(
        "contact/inquiry/",
        views.submit_guest_inquiry,
        name="submit_guest_inquiry",
    ),
    path(
        "analytics/event/",
        views.record_funnel_event_beacon,
        name="record_funnel_event",
    ),
    path(
        "dashboard/teacher/analytics/",
        views.teacher_analytics,
        name="teacher_analytics",
    ),
    path(
        "teacher/settings/account/",
        views.teacher_settings_account,
        name="teacher_settings_account",
    ),
    path(
        "teacher/settings/password/",
        views.teacher_change_password,
        name="teacher_change_password",
    ),
    path(
        "teacher/settings/portfolio/",
        views.teacher_settings_portfolio,
        name="teacher_settings_portfolio",
    ),
    path(
        "teacher/settings/booking/",
        views.teacher_settings_booking,
        name="teacher_settings_booking",
    ),
    path(
        "teacher/certificates/add/",
        views.teacher_certificate_add,
        name="teacher_certificate_add",
    ),
    path(
        "teacher/certificates/<int:certificate_id>/delete/",
        views.teacher_certificate_delete,
        name="teacher_certificate_delete",
    ),
]

from django.urls import path

from . import views

app_name = "packages"

urlpatterns = [
    path(
        "offers/<int:offer_id>/checkout-preview/",
        views.offer_checkout_preview,
        name="offer_checkout_preview",
    ),
    path(
        "offers/<int:offer_id>/purchase/",
        views.purchase_from_wallet,
        name="purchase_from_wallet",
    ),
    path(
        "single-lesson/<str:lesson_option>/checkout-preview/",
        views.single_lesson_checkout_preview,
        name="single_lesson_checkout_preview",
    ),
    path(
        "my/",
        views.student_packages,
        name="student_packages",
    ),
    path(
        "my/<int:package_id>/cancellation-preview/",
        views.student_package_clawback_preview,
        name="student_package_clawback_preview",
    ),
    path(
        "my/<int:package_id>/cancel/",
        views.student_package_cancel,
        name="student_package_cancel",
    ),
    path(
        "teacher/",
        views.teacher_packages,
        name="teacher_packages",
    ),
    path(
        "teacher/offers/standard/<int:offer_id>/update/",
        views.teacher_standard_offer_update,
        name="teacher_standard_offer_update",
    ),
    path(
        "teacher/offers/custom/create/",
        views.teacher_custom_offer_create,
        name="teacher_custom_offer_create",
    ),
    path(
        "teacher/offers/custom/<int:offer_id>/update/",
        views.teacher_custom_offer_update,
        name="teacher_custom_offer_update",
    ),
    path(
        "teacher/offers/<int:offer_id>/toggle-active/",
        views.teacher_offer_toggle_active,
        name="teacher_offer_toggle_active",
    ),
    path(
        "teacher/student-packages/<int:package_id>/extend-expiry/",
        views.teacher_extend_package_expiry,
        name="teacher_extend_package_expiry",
    ),
    path(
        "teacher/student-packages/<int:package_id>/clawback-preview/",
        views.teacher_package_clawback_preview,
        name="teacher_package_clawback_preview",
    ),
]

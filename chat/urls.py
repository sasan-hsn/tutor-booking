from django.urls import path

from . import views

app_name = "chat"

urlpatterns = [
    path("", views.inbox_view, name="inbox"),
    path("recent-popover/", views.recent_popover_view, name="recent_popover"),
    path(
        "with/<str:username>/",
        views.start_conversation,
        name="start_conversation",
    ),
    path(
        "<uuid:conversation_id>/", views.conversation_detail, name="conversation_detail"
    ),
    path(
        "<uuid:conversation_id>/history/",
        views.conversation_history,
        name="conversation_history",
    ),
    path("<uuid:conversation_id>/send/", views.send_message_view, name="send_message"),
]

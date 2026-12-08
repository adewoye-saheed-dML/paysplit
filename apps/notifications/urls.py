from django.urls import path

from apps.notifications import views

urlpatterns = [
    path("notifications", views.NotificationListView.as_view(), name="notifications-list"),
    path("notifications/read-all", views.NotificationReadAllView.as_view(), name="notifications-read-all"),
    path("notifications/<uuid:notification_id>/read", views.NotificationReadView.as_view(), name="notifications-read"),
    path("me/notification-preferences", views.NotificationPreferenceView.as_view(), name="notification-preferences"),
]

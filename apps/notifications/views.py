from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.generics import ListAPIView
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.permissions import IsCustomer
from apps.notifications.models import Notification
from apps.notifications.serializers import NotificationPreferenceSerializer, NotificationSerializer
from apps.notifications.services import get_preferences


@extend_schema(tags=["Notifications"])
class NotificationListView(ListAPIView):
    permission_classes = [IsCustomer]
    serializer_class = NotificationSerializer

    def get_queryset(self):
        qs = Notification.objects.filter(user=self.request.user)
        if self.request.query_params.get("unread") in ("true", "1"):
            qs = qs.filter(read_at__isnull=True)
        return qs


@extend_schema(tags=["Notifications"], request=None, responses={200: NotificationSerializer})
class NotificationReadView(APIView):
    permission_classes = [IsCustomer]

    def post(self, request, notification_id):
        notif = get_object_or_404(Notification, id=notification_id, user=request.user)
        if not notif.read_at:
            notif.read_at = timezone.now()
            notif.save(update_fields=["read_at"])
        return Response(NotificationSerializer(notif).data)


@extend_schema(tags=["Notifications"], request=None, responses={200: dict})
class NotificationReadAllView(APIView):
    permission_classes = [IsCustomer]

    def post(self, request):
        updated = Notification.objects.filter(user=request.user, read_at__isnull=True).update(read_at=timezone.now())
        return Response({"marked_read": updated})


@extend_schema(tags=["Notifications"])
class NotificationPreferenceView(APIView):
    permission_classes = [IsCustomer]

    @extend_schema(responses={200: NotificationPreferenceSerializer})
    def get(self, request):
        pref = get_preferences(request.user)
        return Response(NotificationPreferenceSerializer(pref).data)

    @extend_schema(request=NotificationPreferenceSerializer, responses={200: NotificationPreferenceSerializer})
    def put(self, request):
        pref = get_preferences(request.user)
        s = NotificationPreferenceSerializer(instance=pref, data=request.data)
        s.is_valid(raise_exception=True)
        s.save()
        return Response(NotificationPreferenceSerializer(pref).data)

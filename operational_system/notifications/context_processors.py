def notification_counts(request):
    if not request.user.is_authenticated:
        return {
            "unread_notifications_count": 0,
        }

    if getattr(request.user, "role", "") == "field_worker":
        from .work_order_services import (
            worker_notification_queryset,
        )

        notifications = worker_notification_queryset(
            request.user,
        )
    else:
        notifications = request.user.notifications.all()

    return {
        "unread_notifications_count": (
            notifications.filter(
                is_read=False,
            ).count()
        ),
    }
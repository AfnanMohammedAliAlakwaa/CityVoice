from django.core.paginator import Paginator
from django.shortcuts import (
    get_object_or_404,
    redirect,
    render,
)
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from field_worker_portal.decorators import (
    field_worker_required,
)

from .work_order_services import (
    worker_notification_queryset,
)


@field_worker_required
def inbox(request):
    """عرض الإشعارات المحفوظة الخاصة بالعامل."""

    notifications = worker_notification_queryset(
        request.user,
    )

    unread_count = notifications.filter(
        is_read=False,
    ).count()

    paginator = Paginator(notifications, 20)

    page = paginator.get_page(
        request.GET.get("page"),
    )

    return render(
        request,
        "field_worker_portal/notifications.html",
        {
            "notification_items": page.object_list,
            "notifications_page": page,
            "new_notifications_count": unread_count,
            "unread_notifications_count": unread_count,
        },
    )


@field_worker_required
@require_POST
def mark_read(request, notification_id):
    """تحديد إشعار العامل كمقروء وفتح المهمة المرتبطة."""

    notification = get_object_or_404(
        worker_notification_queryset(request.user),
        pk=notification_id,
    )

    worker_notification_queryset(
        request.user,
    ).filter(
        pk=notification.pk,
        is_read=False,
    ).update(
        is_read=True,
        read_at=timezone.now(),
    )

    if notification.work_order_id:
        return redirect(
            reverse(
                "field_worker_portal:task_detail",
                kwargs={
                    "order_id": notification.work_order_id,
                },
            )
        )

    return redirect(
        "field_worker_portal:notifications",
    )


@field_worker_required
@require_POST
def mark_all_read(request):
    """تحديد إشعارات العامل الحالي فقط كمقروءة."""

    worker_notification_queryset(
        request.user,
    ).filter(
        is_read=False,
    ).update(
        is_read=True,
        read_at=timezone.now(),
    )

    return redirect(
        "field_worker_portal:notifications",
    )
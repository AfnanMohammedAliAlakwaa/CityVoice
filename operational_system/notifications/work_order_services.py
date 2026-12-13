from django.contrib.auth import get_user_model
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from maintenance.models import WorkOrder
from maintenance.team_operations import visible_work_orders

from .models import Notification


def worker_notification_queryset(user):
    """إشعارات العامل المرتبطة بالمهام المسموح له بمشاهدتها."""

    if (
        not user.is_authenticated
        or not user.is_active
        or getattr(user, "role", "") != "field_worker"
    ):
        return Notification.objects.none()

    visible_ids = (
        visible_work_orders(user)
        .order_by()
        .values("pk")
    )

    return (
        Notification.objects.filter(
            recipient_id=user.pk,
            work_order_id__in=visible_ids,
        )
        .exclude(event_key="")
        .select_related(
            "work_order",
            "work_order__complaint__service",
        )
        .order_by("-created_at", "-pk")
    )


def _event_content(order, event, is_responsible):
    code = f"WO-{order.pk:06d}"

    leader = (
        order.assigned_to.get_full_name().strip()
        or order.assigned_to.username
    )

    if event in {"assigned", "reassigned"}:
        if event == "reassigned":
            title = (
                "أُعيد إسناد مهمة إليك"
                if is_responsible
                else "أُعيد إسناد مهمة لفريقك"
            )
        else:
            title = (
                "تم إسناد مهمة جديدة إليك"
                if is_responsible
                else "تم إسناد مهمة جديدة لفريقك"
            )

        if is_responsible:
            message = (
                f"أُسند أمر العمل {code} إليك "
                "بصفتك قائد الفريق. "
                "المهمة بانتظار قبولك."
            )
        else:
            message = (
                f"أُسند أمر العمل {code} إلى فريقك، "
                f"وهو بانتظار قبول قائد الفريق {leader}."
            )

    elif event == "accepted":
        title = "تم قبول المهمة"
        message = (
            f"قبل قائد الفريق {leader} أمر العمل {code}. "
            "يمكنك متابعة المهمة من صفحة المهام."
        )

    elif event == "started":
        title = "بدأ تنفيذ المهمة"
        message = (
            f"بدأ قائد الفريق {leader} "
            f"تنفيذ أمر العمل {code}."
        )

    elif event == "completed":
        if (
            order.completion_result
            == WorkOrder.CompletionResult.REPAIRED
        ):
            title = "تم إنجاز المهمة"
        else:
            title = "تم تسجيل نتيجة الصيانة"

        result = (
            order.get_completion_result_display()
            if order.completion_result
            else "مكتملة وفق السجل"
        )

        message = (
            f"سجّل قائد الفريق {leader} "
            f"نتيجة أمر العمل {code}: {result}."
        )

        if order.completion_result in {
            WorkOrder.CompletionResult.PARTIALLY_REPAIRED,
            WorkOrder.CompletionResult.NOT_REPAIRED,
        }:
            message += " أُعيد البلاغ إلى البلدية للمتابعة."

    elif event == "cancelled":
        title = "أُلغي أمر العمل"
        message = f"أُلغي أمر العمل {code}."

    else:
        raise ValueError("Unsupported work-order event")

    return title, message


@transaction.atomic
def notify_work_order_event(
    work_order,
    event,
    actor=None,
    event_key=None,
    occurred_at=None,
    acknowledge_actor=True,
):
    """حفظ إشعار الحدث لكل مستلم مع منع تكراره."""

    expected_statuses = {
        "assigned": WorkOrder.Status.ASSIGNED,
        "reassigned": WorkOrder.Status.ASSIGNED,
        "accepted": WorkOrder.Status.ACCEPTED,
        "started": WorkOrder.Status.IN_PROGRESS,
        "completed": WorkOrder.Status.COMPLETED,
        "cancelled": WorkOrder.Status.CANCELLED,
    }

    if event not in expected_statuses:
        raise ValueError("Unsupported work-order event")

    if event == "reassigned" and not event_key:
        raise ValueError(
            "Reassignment needs its assignment-history event key"
        )

    event_key = event_key or event

    if not event_key.strip() or len(event_key) > 100:
        raise ValueError("Invalid notification event key")

    order = (
        WorkOrder.objects
        .select_for_update(of=("self",))
        .select_related(
            "assigned_to",
            "complaint",
            "team",
        )
        .get(pk=work_order.pk)
    )

    if order.status != expected_statuses[event]:
        raise ValueError(
            "Notification event does not match the saved order status"
        )

    User = get_user_model()

    recipients = User.objects.filter(
        role="field_worker",
        is_active=True,
    )

    if order.team_id:
        recipients = (
            recipients.filter(
                maintenance_team_memberships__team_id=order.team_id,
                worker_service_id=order.complaint.service_id,
            )
            .distinct()
        )
    else:
        # دعم أوامر العمل الفردية القديمة.
        recipients = recipients.filter(
            pk=order.assigned_to_id,
        )

    actor_id = getattr(actor, "pk", None)

    if actor_id:
        # لا يحتاج منفذ الإجراء إلى إشعار بما فعله بنفسه.
        recipients = recipients.exclude(pk=actor_id)

        if acknowledge_actor:
            Notification.objects.filter(
                recipient_id=actor_id,
                work_order_id=order.pk,
                is_read=False,
            ).update(
                is_read=True,
                read_at=timezone.now(),
            )

    event_times = {
        "assigned": order.created_at,
        "reassigned": order.updated_at,
        "accepted": order.accepted_at,
        "started": order.started_at,
        "completed": order.completed_at,
        "cancelled": order.updated_at,
    }

    event_time = (
        occurred_at
        or event_times[event]
        or order.updated_at
    )

    link = reverse(
        "field_worker_portal:task_detail",
        kwargs={"order_id": order.pk},
    )

    created_count = 0

    for recipient in recipients:
        title, message = _event_content(
            order,
            event,
            recipient.pk == order.assigned_to_id,
        )

        notification, created = (
            Notification.objects.get_or_create(
                recipient_id=recipient.pk,
                work_order_id=order.pk,
                event_key=event_key,
                defaults={
                    "title": title,
                    "message": message,
                    "link": link,
                },
            )
        )

        if created:
            # استخدام وقت الحدث المسجل في أمر العمل.
            Notification.objects.filter(
                pk=notification.pk,
            ).update(
                created_at=event_time,
            )

            created_count += 1

    return created_count
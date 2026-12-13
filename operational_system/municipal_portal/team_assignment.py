from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction

from complaints.models import Complaint, ComplaintHistory
from maintenance.models import (
    WorkOrder,
    WorkOrderAssignmentHistory,
    WorkOrderQueueEntry,
)
from maintenance.team_operations import lock_team_and_leader
from notifications.work_order_services import (
    notify_work_order_event,
)
from maintenance.queue_services import (
    lock_assignment_service,
)

def _lock_issuer(issuer_id):
    issuer = (
        get_user_model().objects
        .select_for_update()
        .get(pk=issuer_id)
    )

    if (
        not issuer.is_active
        or issuer.role not in {
            "municipal_employee",
            "municipal_manager",
        }
    ):
        raise ValidationError(
            "إصدار أمر العمل يتطلب حسابًا نشطًا "
            "لموظف البلدية أو مدير البلدية."
        )

    return issuer


def _label(user):
    name = user.get_full_name().strip()

    if name:
        return f"{name} — {user.username}"

    return user.username


@transaction.atomic
def assign_complaint(
    complaint_id,
    issuer_id,
    team_id,
    instructions="",
    *,
    queue_entry_id=None,
):
    service_id = (
        Complaint.objects
        .values_list("service_id", flat=True)
        .get(pk=complaint_id)
    )

    lock_assignment_service(service_id)

    complaint = (
        Complaint.objects
        .select_for_update()
        .get(pk=complaint_id)
    )

    if complaint.service_id != service_id:
        raise ValidationError(
            "تغيرت خدمة البلاغ. حدّث الصفحة وأعد المحاولة."
        )

    if complaint.status != Complaint.Status.UNDER_REVIEW:
        raise ValidationError(
            "يجب حفظ مراجعة البلاغ أولًا، "
            "ولا يُسمح بالإسناد من حالته الحالية."
        )

    if WorkOrder.objects.filter(
        complaint_id=complaint.pk,
    ).exists():
        raise ValidationError(
            "يوجد أمر عمل لهذا البلاغ بالفعل. "
            "لم يتم إنشاء أمر آخر."
        )

    waiting = (
        WorkOrderQueueEntry.objects
        .filter(
            service_id=service_id,
            status=WorkOrderQueueEntry.Status.WAITING,
        )
        .order_by("created_at", "pk")
    )

    if queue_entry_id is None:
        if waiting.exists():
            raise ValidationError(
                "توجد طلبات انتظار لهذه الخدمة "
                "لها أولوية الإسناد. "
                "استخدم خيار الإسناد التلقائي."
            )

    else:
        first = waiting.first()

        if (
            first is None
            or first.pk != queue_entry_id
            or first.complaint_id != complaint.pk
        ):
            raise ValidationError(
                "طلب الانتظار غير صالح "
                "أو ليس الأقدم لهذه الخدمة."
            )

    team, leader = lock_team_and_leader(
        team_id,
        complaint.service_id,
    )

    issuer = _lock_issuer(issuer_id)

    old_status = complaint.status
    old_status_label = complaint.get_status_display()

    order = WorkOrder(
        complaint=complaint,
        team=team,
        assigned_to=leader,
        assigned_by=issuer,
        status=WorkOrder.Status.ASSIGNED,
        instructions=instructions.strip(),
        scheduled_for=None,
    )

    order.full_clean()
    order.save()

    changes = {
        "status": {
            "label": "الحالة",
            "old_value": old_status,
            "new_value": complaint.status,
            "old": old_status_label,
            "new": complaint.get_status_display(),
        },
        "team": {
            "label": "فريق الصيانة",
            "old_value": None,
            "new_value": team.pk,
            "old": "لم يُسند",
            "new": team.name,
        },
        "assigned_to": {
            "label": "قائد الفريق المسؤول",
            "old_value": None,
            "new_value": leader.pk,
            "old": "لم يُسند",
            "new": _label(leader),
        },
        "work_order": {
            "label": "رقم أمر العمل",
            "old_value": None,
            "new_value": order.pk,
            "old": "لا يوجد",
            "new": str(order.pk),
        },
    }

    if order.instructions:
        changes["instructions"] = {
            "label": "تعليمات التنفيذ",
            "old_value": "",
            "new_value": order.instructions,
            "old": "لا توجد",
            "new": order.instructions,
        }

    ComplaintHistory.objects.create(
        complaint=complaint,
        actor=issuer,
        action=ComplaintHistory.Action.ASSIGNED,
        notes=(
            f"تم إسناد أمر العمل إلى {team.name}، "
            f"والمسؤول عنه {_label(leader)}."
        ),
        changes=changes,
    )

    notify_work_order_event(
        order,
        "assigned",
        actor=issuer,
    )

    return order


@transaction.atomic
def reassign_order(
    order_id,
    issuer_id,
    team_id,
    reason,
):
    service_id = (
        WorkOrder.objects
        .values_list("complaint__service_id", flat=True)
        .get(pk=order_id)
    )

    lock_assignment_service(service_id)

    order = (
        WorkOrder.objects
        .select_for_update(of=("self",))
        .select_related(
            "complaint",
            "assigned_to",
            "team",
        )
        .get(pk=order_id)
    )

    if order.complaint.service_id != service_id:
        raise ValidationError(
            "تغيرت خدمة البلاغ. حدّث الصفحة وأعد المحاولة."
        )

    if order.status != WorkOrder.Status.ASSIGNED:
        raise ValidationError(
            "يمكن إعادة الإسناد فقط قبل أن يقبل "
            "قائد الفريق المهمة."
        )

    if order.team_id == team_id:
        raise ValidationError(
            {
                "team": (
                    "اختر فريقًا مختلفًا عن الفريق الحالي."
                ),
            }
        )

    team, leader = lock_team_and_leader(
        team_id,
        order.complaint.service_id,
    )

    issuer = _lock_issuer(issuer_id)

    reason = reason.strip()

    if len(reason) < 5 or len(reason) > 1000:
        raise ValidationError(
            {
                "reason": (
                    "اكتب سببًا واضحًا من 5 إلى 1000 حرف."
                ),
            }
        )

    if leader.pk == order.assigned_to_id:
        raise ValidationError(
            {
                "team": (
                    "اختر فريقًا له قائد مختلف "
                    "عن المسؤول الحالي."
                ),
            }
        )

    previous_worker = order.assigned_to
    previous_team = order.team

    order.team = team
    order.assigned_to = leader
    order.full_clean()

    history = WorkOrderAssignmentHistory(
        work_order=order,
        previous_assigned_to=previous_worker,
        new_assigned_to=leader,
        reassigned_by=issuer,
        reason=reason,
    )

    history.full_clean()
    history.save()

    order.save(
        update_fields=[
            "team",
            "assigned_to",
            "updated_at",
        ]
    )

    ComplaintHistory.objects.create(
        complaint=order.complaint,
        actor=issuer,
        action=ComplaintHistory.Action.UPDATED,
        notes=(
            f"أُعيد إسناد أمر العمل إلى {team.name}. "
            f"السبب: {reason}"
        ),
        changes={
            "team": {
                "label": "فريق الصيانة",
                "old_value": (
                    previous_team.pk
                    if previous_team
                    else None
                ),
                "new_value": team.pk,
                "old": (
                    previous_team.name
                    if previous_team
                    else "دون فريق"
                ),
                "new": team.name,
            },
            "assigned_to": {
                "label": "قائد الفريق المسؤول",
                "old_value": previous_worker.pk,
                "new_value": leader.pk,
                "old": _label(previous_worker),
                "new": _label(leader),
            },
        },
    )

    notify_work_order_event(
        order,
        "reassigned",
        actor=issuer,
        event_key=f"reassigned:{history.pk}",
        occurred_at=history.created_at,
    )
    from maintenance.queue_services import dispatch_waiting

    dispatch_waiting(
        service_id,
        preferred_team_id=(
            previous_team.pk
            if previous_team is not None
            else None
        ),
    )

    return order


from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from complaints.models import Complaint, ComplaintHistory
from municipal_services.models import MunicipalService

from .models import WorkOrder, WorkOrderQueueEntry
from .team_availability import available_teams


MUNICIPAL_ROLES = (
    "municipal_employee",
    "municipal_manager",
)


def lock_assignment_service(
    service_id,
    require_active=True,
):
    """توحيد ترتيب معالجة الإسنادات داخل الخدمة."""

    service = (
        MunicipalService.objects
        .select_for_update()
        .get(pk=service_id)
    )

    if require_active and not service.is_active:
        raise ValidationError(
            "الخدمة غير مفعّلة حاليًا."
        )

    return service


def _active_requester(user_id):
    return (
        get_user_model().objects
        .select_for_update()
        .filter(
            pk=user_id,
            is_active=True,
            role__in=MUNICIPAL_ROLES,
        )
        .first()
    )


def _finish_entry(
    entry,
    status,
    note,
    work_order=None,
    actor=None,
):
    entry.status = status
    entry.status_note = note
    entry.work_order = work_order
    entry.processed_at = timezone.now()

    entry.save(
        update_fields=[
            "status",
            "status_note",
            "work_order",
            "processed_at",
            "updated_at",
        ]
    )

    ComplaintHistory.objects.create(
        complaint_id=entry.complaint_id,
        actor=actor,
        action=ComplaintHistory.Action.UPDATED,
        notes=note,
        changes={
            "assignment_queue": {
                "label": "طلب الإسناد التلقائي",
                "old_value": "waiting",
                "new_value": status,
                "old": "بانتظار توفر فريق",
                "new": entry.get_status_display(),
            },
        },
    )


@transaction.atomic
def dispatch_waiting(
    service_id,
    preferred_team_id=None,
):
    """إسناد أقدم الطلبات إلى فرق الخدمة المتاحة."""

    from municipal_portal.team_assignment import (
        assign_complaint,
    )

    service = lock_assignment_service(
        service_id,
        require_active=False,
    )

    if not service.is_active:
        return []

    issued_orders = []
    unavailable_ids = set()

    while True:
        team_ids = list(
            available_teams(service_id)
            .exclude(pk__in=unavailable_ids)
            .values_list("pk", flat=True)
        )

        if not team_ids:
            break

        if preferred_team_id in team_ids:
            team_id = preferred_team_id
        else:
            team_id = team_ids[0]

        next_request = (
            WorkOrderQueueEntry.objects
            .filter(
                service_id=service_id,
                status=WorkOrderQueueEntry.Status.WAITING,
            )
            .order_by("created_at", "pk")
            .values("pk", "complaint_id")
            .first()
        )

        if next_request is None:
            break

        complaint = (
            Complaint.objects
            .select_for_update()
            .get(pk=next_request["complaint_id"])
        )

        entry = (
            WorkOrderQueueEntry.objects
            .select_for_update()
            .get(pk=next_request["pk"])
        )

        if entry.status != WorkOrderQueueEntry.Status.WAITING:
            continue

        invalid_reason = None

        if complaint.service_id != service_id:
            invalid_reason = (
                "أُلغي طلب الانتظار لأن خدمة البلاغ تغيرت. "
                "أعد مراجعته وإسناده."
            )

        elif WorkOrder.objects.filter(
            complaint_id=complaint.pk,
        ).exists():
            invalid_reason = (
                "أُلغي طلب الانتظار لوجود أمر عمل "
                "لهذا البلاغ بالفعل."
            )

        elif complaint.status != Complaint.Status.UNDER_REVIEW:
            invalid_reason = (
                "أُلغي طلب الانتظار لأن البلاغ لم يعد "
                "في حالة تسمح بالإسناد."
            )

        requester = _active_requester(
            entry.requested_by_id,
        )

        if invalid_reason is None and requester is None:
            invalid_reason = (
                "أُلغي طلب الانتظار لأن حساب طالب الإسناد "
                "لم يعد مخولًا. أعد طلب الإسناد بحساب مخول."
            )

        if invalid_reason is not None:
            _finish_entry(
                entry,
                WorkOrderQueueEntry.Status.CANCELLED,
                invalid_reason,
            )
            continue

        try:
            order = assign_complaint(
                complaint.pk,
                requester.pk,
                team_id,
                entry.instructions,
                queue_entry_id=entry.pk,
            )

        except ValidationError as error:
            # ربما تغير قائد الفريق أو توفره بعد الاستعلام.
            team_error = (
                hasattr(error, "message_dict")
                and set(error.message_dict).issubset(
                    {"team", "assigned_to"}
                )
            )

            if not team_error:
                raise

            unavailable_ids.add(team_id)
            continue

        _finish_entry(
            entry,
            WorkOrderQueueEntry.Status.ASSIGNED,
            (
                "تم الإسناد تلقائيًا من قائمة الانتظار "
                f"إلى {order.team.name}، "
                f"بأمر العمل WO-{order.pk:06d}."
            ),
            work_order=order,
            actor=requester,
        )

        issued_orders.append(order)

    return issued_orders


@transaction.atomic
def request_auto_assignment(
    complaint_id,
    requester_id,
    instructions="",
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

    requester = _active_requester(requester_id)

    if requester is None:
        raise ValidationError(
            "طلب الإسناد يتطلب حسابًا نشطًا "
            "لموظف البلدية أو مديرها."
        )

    if complaint.status != Complaint.Status.UNDER_REVIEW:
        raise ValidationError(
            "يجب اعتماد مراجعة البلاغ "
            "قبل طلب الإسناد التلقائي."
        )

    if WorkOrder.objects.filter(
        complaint_id=complaint.pk,
    ).exists():
        raise ValidationError(
            "يوجد أمر عمل لهذا البلاغ بالفعل."
        )

    entry = (
        WorkOrderQueueEntry.objects
        .select_for_update()
        .filter(
            complaint=complaint,
            status=WorkOrderQueueEntry.Status.WAITING,
        )
        .first()
    )

    if entry is None:
        entry = WorkOrderQueueEntry.objects.create(
            complaint=complaint,
            service_id=service_id,
            requested_by=requester,
            instructions=(instructions or "").strip(),
        )

        ComplaintHistory.objects.create(
            complaint=complaint,
            actor=requester,
            action=ComplaintHistory.Action.UPDATED,
            notes=(
                "تم تسجيل طلب الإسناد التلقائي لأول فريق "
                "متاح من خدمة البلاغ، حسب أقدمية الانتظار."
            ),
            changes={
                "assignment_queue": {
                    "label": "طلب الإسناد التلقائي",
                    "old_value": None,
                    "new_value": entry.pk,
                    "old": "لا يوجد",
                    "new": "بانتظار توفر فريق",
                },
            },
        )

    # قد يكون فريق قد أصبح متاحًا أثناء تعبئة النموذج.
    dispatch_waiting(service_id)

    entry.refresh_from_db()

    return entry


@transaction.atomic
def cancel_auto_assignment(
    complaint_id,
    actor_id,
):
    service_id = (
        Complaint.objects
        .values_list("service_id", flat=True)
        .get(pk=complaint_id)
    )

    lock_assignment_service(
        service_id,
        require_active=False,
    )

    complaint = (
        Complaint.objects
        .select_for_update()
        .get(pk=complaint_id)
    )

    if complaint.service_id != service_id:
        raise ValidationError(
            "تغيرت خدمة البلاغ. حدّث الصفحة وأعد المحاولة."
        )

    actor = _active_requester(actor_id)

    if actor is None:
        raise ValidationError(
            "إلغاء الانتظار يتطلب حسابًا مخولًا من البلدية."
        )

    entry = (
        WorkOrderQueueEntry.objects
        .select_for_update()
        .filter(
            complaint=complaint,
            status=WorkOrderQueueEntry.Status.WAITING,
        )
        .first()
    )

    if entry is None:
        raise ValidationError(
            "لا يوجد طلب انتظار نشط؛ ربما أُسند "
            "البلاغ بالفعل. حدّث الصفحة."
        )

    _finish_entry(
        entry,
        WorkOrderQueueEntry.Status.CANCELLED,
        (
            "ألغى موظف البلدية طلب الإسناد التلقائي "
            "قبل إنشاء أمر العمل."
        ),
        actor=actor,
    )

    return entry
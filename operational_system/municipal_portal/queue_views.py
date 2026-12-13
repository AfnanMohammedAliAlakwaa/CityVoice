from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.shortcuts import redirect

from complaints.models import Complaint
from maintenance.models import WorkOrderQueueEntry
from maintenance.queue_services import (
    cancel_auto_assignment,
    request_auto_assignment,
)

from .team_assignment_forms import AutoAssignmentForm


def handle_queue_action(request, complaint):
    action = request.POST.get("action", "")

    if action == "queue":
        prefix = (
            "assignment"
            if "assignment-instructions" in request.POST
            else "queue"
        )

        form = AutoAssignmentForm(
            request.POST,
            prefix=prefix,
        )

        if not form.is_valid():
            messages.error(
                request,
                " ".join(
                    error
                    for errors in form.errors.values()
                    for error in errors
                ),
            )

        else:
            try:
                entry = request_auto_assignment(
                    complaint.pk,
                    request.user.pk,
                    form.cleaned_data["instructions"],
                )

            except ValidationError as error:
                messages.error(
                    request,
                    " ".join(error.messages),
                )

            else:
                if (
                    entry.status
                    == WorkOrderQueueEntry.Status.ASSIGNED
                ):
                    messages.success(
                        request,
                        "توفر فريق وتم الإسناد تلقائيًا "
                        f"بأمر العمل WO-{entry.work_order_id:06d}.",
                    )

                else:
                    messages.success(
                        request,
                        "أُضيف البلاغ إلى قائمة الانتظار. "
                        "سيُسند تلقائيًا لأول فريق متاح "
                        "من نفس الخدمة، حسب أقدمية الانتظار.",
                    )

    elif action == "cancel_queue":
        try:
            cancel_auto_assignment(
                complaint.pk,
                request.user.pk,
            )

        except ValidationError as error:
            messages.error(
                request,
                " ".join(error.messages),
            )

        else:
            messages.success(
                request,
                "تم إلغاء طلب الانتظار. يمكنك مراجعة "
                "البلاغ أو إسناده مجددًا.",
            )

    else:
        messages.error(
            request,
            "الإجراء المطلوب غير معروف.",
        )

    return redirect(
        "municipal_portal:complaint_detail",
        reference_number=complaint.reference_number,
    )


def build_queue_context(
    complaint,
    assignment_form,
    work_order,
):
    waiting = WorkOrderQueueEntry.objects.filter(
        service_id=complaint.service_id,
        status=WorkOrderQueueEntry.Status.WAITING,
    )

    queue_entry = (
        WorkOrderQueueEntry.objects
        .filter(
            complaint=complaint,
            status=WorkOrderQueueEntry.Status.WAITING,
        )
        .select_related("requested_by")
        .first()
    )

    latest_entry = (
        WorkOrderQueueEntry.objects
        .filter(complaint=complaint)
        .order_by("-created_at", "-pk")
        .first()
    )

    teams = assignment_form.fields["team"].queryset

    has_teams = teams.exists()
    has_free_teams = teams.filter(is_busy=False).exists()
    waiting_count = waiting.count()

    ready = (
        complaint.status == Complaint.Status.UNDER_REVIEW
        and work_order is None
        and queue_entry is None
    )

    position = None

    if queue_entry is not None:
        position = waiting.filter(
            Q(created_at__lt=queue_entry.created_at)
            | Q(
                created_at=queue_entry.created_at,
                pk__lte=queue_entry.pk,
            )
        ).count()

    return {
        "queue_form": AutoAssignmentForm(prefix="queue"),
        "queue_entry": queue_entry,
        "latest_queue_entry": latest_entry,
        "queue_position": position,
        "service_waiting_count": waiting_count,
        "can_auto_assign": (
            ready
            and has_teams
            and (
                not has_free_teams
                or waiting_count > 0
            )
        ),
        "queue_no_eligible_teams": (
            ready and not has_teams
        ),
    }
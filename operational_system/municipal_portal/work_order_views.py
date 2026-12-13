from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from maintenance.models import WorkOrder

from .decorators import municipal_required
from .team_assignment import reassign_order
from .team_assignment_forms import WorkOrderReassignmentForm


@municipal_required
@require_POST
def reassign_work_order(request, work_order_id):
    order = get_object_or_404(
        WorkOrder.objects.select_related(
            "complaint",
            "team",
        ),
        pk=work_order_id,
    )

    redirect_url = reverse(
        "municipal_portal:work_order_list"
    )

    requested_next = request.POST.get(
        "next",
        "",
    )

    if url_has_allowed_host_and_scheme(
        url=requested_next,
        allowed_hosts={
            request.get_host(),
        },
        require_https=request.is_secure(),
    ):
        redirect_url = requested_next

    form = WorkOrderReassignmentForm(
        request.POST,
        work_order=order,
    )

    if form.is_valid():
        try:
            order = reassign_order(
                order.pk,
                request.user.pk,
                form.cleaned_data["team"].pk,
                form.cleaned_data["reason"],
            )

        except ValidationError as error:
            messages.error(
                request,
                " ".join(error.messages),
            )

        else:
            messages.success(
                request,
                (
                    "تمت إعادة إسناد أمر العمل "
                    f"WO-{order.pk:06d} "
                    f"إلى {order.team.name}."
                ),
            )

    else:
        error_text = " ".join(
            str(error)
            for errors in form.errors.values()
            for error in errors
        )

        messages.error(
            request,
            error_text or "تعذر إعادة إسناد أمر العمل.",
        )

    return redirect(redirect_url)
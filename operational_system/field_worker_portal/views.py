from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import (
    require_http_methods,
    require_POST,
)

from assets.models import MunicipalAsset
from maintenance.models import WorkOrder
from maintenance.team_operations import (
    lock_manageable_order,
    visible_work_orders,
)

from .decorators import field_worker_required
from .forms import WorkerAvatarForm, WorkOrderCompletionForm
from notifications.work_order_services import (
    notify_work_order_event,
    worker_notification_queryset,
)
from maintenance.queue_services import dispatch_waiting

def redirect_authenticated_user(user):
    if user.role == "field_worker":
        return redirect(
            "field_worker_portal:dashboard"
        )

    if user.role in {
        "municipal_employee",
        "municipal_manager",
    }:
        return redirect(
            "municipal_portal:dashboard"
        )

    return redirect("citizen_portal:home")


@require_http_methods(["GET", "POST"])
def worker_login(request):
    if request.user.is_authenticated:
        return redirect_authenticated_user(request.user)

    username = ""

    if request.method == "POST":
        username = request.POST.get(
            "username", ""
        ).strip()

        password = request.POST.get(
            "password", ""
        )

        if not username or not password:
            messages.error(
                request,
                "أدخل اسم المستخدم وكلمة المرور.",
            )

        else:
            user = authenticate(
                request,
                username=username,
                password=password,
            )

            if user is None:
                messages.error(
                    request,
                    "اسم المستخدم أو كلمة المرور غير صحيحة.",
                )

            elif not user.is_active:
                messages.error(
                    request,
                    "هذا الحساب غير نشط. راجع مدير البلدية.",
                )

            elif user.role != "field_worker":
                messages.error(
                    request,
                    "هذا الحساب غير مصرح له بدخول بوابة العامل.",
                )

            else:
                login(request, user)

                return redirect(
                    "field_worker_portal:dashboard"
                )

    return render(
        request,
        "field_worker_portal/login.html",
        {
            "username": username,
        },
    )


def worker_order_queryset(request):
    return visible_work_orders(request.user)


def build_dashboard_context(request, tasks_page=False):
    selected_status = request.GET.get(
        "status", "all"
    ).strip()

    if selected_status not in {
        "all",
        "new",
        "active",
        "completed",
    }:
        selected_status = "all"

    worker_orders = worker_order_queryset(request)

    new_count = worker_orders.filter(
        status=WorkOrder.Status.ASSIGNED,
    ).count()

    active_count = worker_orders.filter(
        status__in=[
            WorkOrder.Status.ACCEPTED,
            WorkOrder.Status.IN_PROGRESS,
        ],
    ).count()

    completed_today_count = worker_orders.filter(
        status=WorkOrder.Status.COMPLETED,
        completed_at__date=timezone.localdate(),
    ).count()

    visible_orders = worker_orders

    if selected_status == "new":
        visible_orders = visible_orders.filter(
            status=WorkOrder.Status.ASSIGNED,
        )

    elif selected_status == "active":
        visible_orders = visible_orders.filter(
            status__in=[
                WorkOrder.Status.ACCEPTED,
                WorkOrder.Status.IN_PROGRESS,
            ],
        )

    elif selected_status == "completed":
        visible_orders = visible_orders.filter(
            status=WorkOrder.Status.COMPLETED,
        )

    elif tasks_page:
        visible_orders = visible_orders.filter(
            status__in=[
                WorkOrder.Status.ASSIGNED,
                WorkOrder.Status.ACCEPTED,
                WorkOrder.Status.IN_PROGRESS,
                WorkOrder.Status.COMPLETED,
            ],
        )

    else:
        visible_orders = visible_orders.filter(
            status__in=[
                WorkOrder.Status.ASSIGNED,
                WorkOrder.Status.ACCEPTED,
                WorkOrder.Status.IN_PROGRESS,
            ],
        )

    return {
        "work_orders": visible_orders.order_by(
            "-created_at", "-pk"
        ),
        "selected_status": selected_status,
        "new_count": new_count,
        "unread_notifications_count": (
            worker_notification_queryset(
                request.user,
            )
            .filter(is_read=False)
            .count()
        ),
        "active_count": active_count,
        "completed_today_count": completed_today_count,
        "tasks_page": tasks_page,
    }


@field_worker_required
def dashboard(request):
    return render(
        request,
        "field_worker_portal/dashboard.html",
        build_dashboard_context(
            request,
            tasks_page=False,
        ),
    )


@field_worker_required
def task_list(request):
    selected_status = request.GET.get(
        "status", "all"
    ).strip()

    if selected_status not in {
        "all",
        "new",
        "active",
        "completed",
    }:
        selected_status = "all"

    orders = worker_order_queryset(request)
    visible = orders

    if selected_status == "new":
        visible = orders.filter(
            status=WorkOrder.Status.ASSIGNED,
        )

    elif selected_status == "active":
        visible = orders.filter(
            status__in=[
                WorkOrder.Status.ACCEPTED,
                WorkOrder.Status.IN_PROGRESS,
            ],
        )

    elif selected_status == "completed":
        visible = orders.filter(
            status=WorkOrder.Status.COMPLETED,
        )

    return render(
        request,
        "field_worker_portal/tasks.html",
        {
            "work_orders": visible.order_by(
                "-created_at", "-pk"
            ),
            "selected_status": selected_status,
            "total_count": orders.count(),
            "new_count": orders.filter(
                status=WorkOrder.Status.ASSIGNED,
            ).count(),
            "active_count": orders.filter(
                status__in=[
                    WorkOrder.Status.ACCEPTED,
                    WorkOrder.Status.IN_PROGRESS,
                ],
            ).count(),
            "completed_count": orders.filter(
                status=WorkOrder.Status.COMPLETED,
            ).count(),
        },
    )


@field_worker_required
def tasks(request):
    return render(
        request,
        "field_worker_portal/dashboard.html",
        build_dashboard_context(
            request,
            tasks_page=True,
        ),
    )


@field_worker_required
def notifications(request):
    orders = list(
        worker_order_queryset(request)
        .filter(
            status=WorkOrder.Status.ASSIGNED,
        )
        .order_by(
            "-created_at",
            "-pk",
        )
    )

    for order in orders:
        if order.can_manage_order:
            order.notification_title = (
                "تم إسناد مهمة جديدة إليك"
            )

            order.notification_note = (
                "هذه المهمة بانتظار قبولك "
                "لبدء متابعة التنفيذ."
            )

        else:
            leader_name = (
                order.assigned_to.get_full_name().strip()
                or order.assigned_to.username
            )

            order.notification_title = (
                "تم إسناد مهمة جديدة لفريقك"
            )

            order.notification_note = (
                f"المهمة بانتظار قبول قائد الفريق {leader_name}. "
                "يمكنك الاطلاع على تفاصيلها، "
                "ويتولى القائد قبولها وتحديث تنفيذها."
            )

    return render(
        request,
        "field_worker_portal/notifications.html",
        {
            "notification_orders": orders,
            "new_notifications_count": len(orders),
        },
    )

def build_task_detail_context(
    work_order,
    completion_form=None,
):
    latitude = None
    longitude = None

    if work_order.complaint.location:
        latitude = format(
            work_order.complaint.location.y,
            ".8f",
        )

        longitude = format(
            work_order.complaint.location.x,
            ".8f",
        )

    if completion_form is None:
        completion_form = WorkOrderCompletionForm()

    return {
        "work_order": work_order,
        "completion_form": completion_form,
        "can_manage_order": bool(
            getattr(
                work_order,
                "can_manage_order",
                False,
            )
        ),
        "complaint_latitude": latitude,
        "complaint_longitude": longitude,
        "maptiler_api_key": getattr(
            settings,
            "MAPTILER_API_KEY",
            "",
        ),
    }


@field_worker_required
def task_detail(request, order_id):
    order = get_object_or_404(
        worker_order_queryset(request),
        pk=order_id,
    )

    return render(
        request,
        "field_worker_portal/task_detail.html",
        build_task_detail_context(order),
    )


@field_worker_required
@require_POST
@transaction.atomic
def accept_task(request, order_id):
    order = lock_manageable_order(
        request.user,
        order_id,
    )

    if order.status != WorkOrder.Status.ASSIGNED:
        messages.error(
            request,
            "لا يمكن قبول هذه المهمة في حالتها الحالية.",
        )
    else:
        order.status = WorkOrder.Status.ACCEPTED
        order.full_clean()
        order.save()

        notify_work_order_event(
            order,
            "accepted",
            actor=request.user,
        )

        messages.success(
            request,
            "تم قبول المهمة بنجاح.",
        )

    return redirect(
        "field_worker_portal:task_detail",
        order_id=order.pk,
    )

@field_worker_required
@require_POST
@transaction.atomic
def start_task(request, order_id):
    order = lock_manageable_order(
        request.user,
        order_id,
    )

    if order.status != WorkOrder.Status.ACCEPTED:
        messages.error(
            request,
            "يجب قبول المهمة قبل بدء التنفيذ.",
        )
    else:
        order.status = WorkOrder.Status.IN_PROGRESS
        order.full_clean()
        order.save()

        asset_id = order.complaint.asset_id

        if asset_id is not None:
            asset = (
                MunicipalAsset.objects
                .select_for_update()
                .get(pk=asset_id)
            )

            asset.status = (
                MunicipalAsset.Status.UNDER_MAINTENANCE
            )

            asset.save(
                update_fields=[
                    "status",
                    "updated_at",
                ]
            )

        notify_work_order_event(
            order,
            "started",
            actor=request.user,
        )

        messages.success(
            request,
            "تم بدء تنفيذ المهمة.",
        )

    return redirect(
        "field_worker_portal:task_detail",
        order_id=order.pk,
    )
@field_worker_required
def achievements(request):
    orders = (
        worker_order_queryset(request)
        .filter(
            status__in=[
                WorkOrder.Status.IN_PROGRESS,
                WorkOrder.Status.COMPLETED,
            ],
        )
        .order_by("-updated_at", "-pk")
    )

    return render(
        request,
        "field_worker_portal/achievements.html",
        {
            "achievement_orders": orders,
            "in_progress_count": orders.filter(
                status=WorkOrder.Status.IN_PROGRESS,
            ).count(),
            "completed_count": orders.filter(
                status=WorkOrder.Status.COMPLETED,
            ).count(),
        },
    )


@field_worker_required
def achievement_detail(request, order_id):
    order = get_object_or_404(
        worker_order_queryset(request),
        pk=order_id,
        status=WorkOrder.Status.COMPLETED,
    )

    return render(
        request,
        "field_worker_portal/achievement_detail.html",
        {
            "work_order": order,
        },
    )


def _add_completion_errors(form, error):
    if hasattr(error, "message_dict"):
        for name, errors in error.message_dict.items():
            for message in errors:
                form.add_error(
                    name if name in form.fields else None,
                    message,
                )

    else:
        for message in error.messages:
            form.add_error(None, message)


@field_worker_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def complete_task(request, order_id):
    order = lock_manageable_order(
        request.user,
        order_id,
    )

    if order.status != WorkOrder.Status.IN_PROGRESS:
        messages.error(
            request,
            "لا يمكن تسجيل الإنجاز قبل بدء تنفيذ المهمة.",
        )

        return redirect(
            "field_worker_portal:task_detail",
            order_id=order.pk,
        )

    if request.method == "POST":
        form = WorkOrderCompletionForm(
            request.POST,
            request.FILES,
            instance=order,
        )

        if form.is_valid():
            completed = form.save(commit=False)

            completed.status = WorkOrder.Status.COMPLETED
            completed.completed_at = timezone.now()

            try:
                completed.full_clean()

            except ValidationError as error:
                _add_completion_errors(form, error)

            else:
                completed.save()

                asset_id = completed.complaint.asset_id

                if asset_id is not None:
                    asset = (
                        MunicipalAsset.objects
                        .select_for_update()
                        .get(pk=asset_id)
                    )

                    asset.condition = (
                        completed.asset_condition_after
                    )

                    fields = [
                        "status",
                        "condition",
                        "updated_at",
                    ]

                    if (
                        completed.completion_result
                        == WorkOrder.CompletionResult.REPAIRED
                    ):
                        asset.status = (
                            MunicipalAsset.Status.OPERATIONAL
                        )

                        asset.last_maintenance_date = (
                            timezone.localdate()
                        )

                        fields.append(
                            "last_maintenance_date"
                        )

                    elif (
                        completed.completion_result
                        == WorkOrder.CompletionResult.PARTIALLY_REPAIRED
                    ):
                        asset.status = (
                            MunicipalAsset.Status.NEEDS_MAINTENANCE
                        )

                        asset.last_maintenance_date = (
                            timezone.localdate()
                        )

                        fields.append(
                            "last_maintenance_date"
                        )

                    else:
                        asset.status = (
                            MunicipalAsset.Status.OUT_OF_SERVICE
                        )

                    asset.save(update_fields=fields)

                notify_work_order_event(
                    completed,
                    "completed",
                    actor=request.user,
                )
                dispatch_waiting(
                    completed.complaint.service_id,
                    preferred_team_id=completed.team_id,
                )

                if (
                    completed.completion_result
                    == WorkOrder.CompletionResult.REPAIRED
                ):
                    message = (
                        "تم تسجيل إنجاز المهمة "
                        "وتحديث الأصل بنجاح."
                    )
                else:
                    message = (
                        "تم تسجيل نتيجة المهمة "
                        "وإعادة البلاغ للمتابعة."
                    )

                messages.success(request, message)

                return redirect(
                    "field_worker_portal:completion_success",
                    order_id=completed.pk,
                )

    else:
        form = WorkOrderCompletionForm(
            instance=order,
        )

    return render(
        request,
        "field_worker_portal/task_completion.html",
        {
            "work_order": order,
            "completion_form": form,
            "can_manage_order": True,
        },
    )

@field_worker_required
def completion_success(request, order_id):
    order = get_object_or_404(
        worker_order_queryset(request),
        pk=order_id,
        status=WorkOrder.Status.COMPLETED,
    )

    return render(
        request,
        "field_worker_portal/task_completion_success.html",
        {
            "work_order": order,
        },
    )


@field_worker_required
@require_http_methods(["GET", "POST"])
def account(request):
    orders = worker_order_queryset(request)

    if request.method == "POST":
        form = WorkerAvatarForm(
            request.POST,
            request.FILES,
            instance=request.user,
        )

        if form.is_valid():
            form.save()

            messages.success(
                request,
                "تم تحديث الصورة الشخصية بنجاح.",
            )

            return redirect(
                "field_worker_portal:account"
            )

        messages.error(
            request,
            "تعذر تحديث الصورة. "
            "تأكد من اختيار صورة صحيحة.",
        )

    else:
        form = WorkerAvatarForm(
            instance=request.user,
        )

    return render(
        request,
        "field_worker_portal/account.html",
        {
            "account_stats": {
                "assigned": orders.filter(
                    status=WorkOrder.Status.ASSIGNED,
                ).count(),
                "active": orders.filter(
                    status__in=[
                        WorkOrder.Status.ACCEPTED,
                        WorkOrder.Status.IN_PROGRESS,
                    ],
                ).count(),
                "completed": orders.filter(
                    status=WorkOrder.Status.COMPLETED,
                ).count(),
            },
            "avatar_form": form,
        },
    )


@require_POST
def worker_logout(request):
    logout(request)

    messages.success(
        request,
        "تم تسجيل الخروج بنجاح.",
    )

    return redirect(
        "field_worker_portal:login"
    )
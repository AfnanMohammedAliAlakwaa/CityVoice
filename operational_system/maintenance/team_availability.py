from django.core.exceptions import ValidationError
from django.db.models import (
    Exists,
    OuterRef,
    Q,
    Subquery,
)

from .models import MaintenanceTeamMember, WorkOrder
from .team_operations import eligible_teams


# هذه الحالات تعني أن الفريق مشغول.
ACTIVE_WORK_ORDER_STATUSES = (
    WorkOrder.Status.ASSIGNED,
    WorkOrder.Status.ACCEPTED,
    WorkOrder.Status.IN_PROGRESS,
)


def active_orders_for_team(
    team_id,
    exclude_order_id=None,
):
    """المهام النشطة للفريق، بما فيها الإسنادات الفردية القديمة لأعضائه."""

    member_ids = (
        MaintenanceTeamMember.objects
        .filter(team_id=team_id)
        .values("worker_id")
    )

    orders = WorkOrder.objects.filter(
        Q(team_id=team_id)
        | Q(
            team__isnull=True,
            assigned_to_id__in=member_ids,
        ),
        status__in=ACTIVE_WORK_ORDER_STATUSES,
    )

    if exclude_order_id is not None:
        orders = orders.exclude(
            pk=exclude_order_id,
        )

    return orders.order_by(
        "created_at",
        "pk",
    )


def teams_with_availability(
    service_id,
    exclude_order_id=None,
):
    """إرجاع فرق الخدمة مع بيان انشغال كل فريق."""

    active_orders = WorkOrder.objects.filter(
        Q(team_id=OuterRef("pk"))
        | Q(
            team__isnull=True,
            assigned_to__maintenance_team_memberships__team_id=OuterRef(
                "pk"
            ),
        ),
        status__in=ACTIVE_WORK_ORDER_STATUSES,
    )

    if exclude_order_id is not None:
        active_orders = active_orders.exclude(
            pk=exclude_order_id,
        )

    active_orders = active_orders.order_by(
        "created_at",
        "pk",
    )

    return eligible_teams(service_id).annotate(
        is_busy=Exists(active_orders),
        busy_work_order_id=Subquery(
            active_orders.values("pk")[:1]
        ),
    )


def available_teams(service_id):
    """فرق الخدمة المتاحة حاليًا."""

    return teams_with_availability(
        service_id,
    ).filter(
        is_busy=False,
    )


def team_choice_label(team):
    """النص الذي سيظهر في قائمة اختيار الفريق."""

    if team.is_busy:
        return (
            f"{team.name} — مشغول حاليًا "
            f"(WO-{team.busy_work_order_id:06d})"
        )

    return f"{team.name} — متاح"


def ensure_team_available(
    team_id,
    exclude_order_id=None,
):
    """إعادة فحص التوفر داخل معاملة الإسناد بعد أخذ الأقفال."""

    busy_order_id = (
        active_orders_for_team(
            team_id,
            exclude_order_id,
        )
        .values_list("pk", flat=True)
        .first()
    )

    if busy_order_id is not None:
        raise ValidationError(
            {
                "team": (
                    "الفريق مشغول حاليًا بأمر العمل "
                    f"WO-{busy_order_id:06d}. "
                    "اختر فريقًا متاحًا أو أضف البلاغ "
                    "إلى قائمة الانتظار."
                ),
            }
        )
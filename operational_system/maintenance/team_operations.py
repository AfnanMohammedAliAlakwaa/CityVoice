from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import (
    BooleanField,
    Case,
    Exists,
    F,
    OuterRef,
    Q,
    Value,
    When,
)
from django.shortcuts import get_object_or_404

from .models import (
    MaintenanceTeam,
    MaintenanceTeamMember,
    WorkOrder,
)


def eligible_teams(service_id):
    """الفرق المفعّلة التي لها قائد نشط ويتبع الخدمة المطلوبة."""

    if not service_id:
        return MaintenanceTeam.objects.none()

    leaders = MaintenanceTeamMember.objects.filter(
        team_id=OuterRef("pk"),
        role=MaintenanceTeamMember.Role.LEADER,
        worker__role="field_worker",
        worker__is_active=True,
        worker__worker_service_id=OuterRef("service_id"),
    )

    return (
        MaintenanceTeam.objects
        .filter(
            service_id=service_id,
            is_active=True,
            service__is_active=True,
        )
        .annotate(
            has_available_leader=Exists(leaders),
        )
        .filter(
            has_available_leader=True,
        )
        .select_related("service")
        .order_by("name", "pk")
    )


def lock_team_and_leader(team_id, service_id):
    """تُستخدم داخل transaction.atomic للتحقق قبل حفظ الإسناد."""

    from django.contrib.auth import get_user_model

    team = (
        MaintenanceTeam.objects
        .select_for_update(of=("self",))
        .select_related("service")
        .filter(
            pk=team_id,
            service_id=service_id,
            is_active=True,
            service__is_active=True,
        )
        .first()
    )

    if team is None:
        raise ValidationError(
            {
                "team": (
                    "اختر فريقًا مفعّلًا يتبع خدمة البلاغ."
                ),
            }
        )

    membership = (
        MaintenanceTeamMember.objects
        .select_for_update()
        .filter(
            team=team,
            role=MaintenanceTeamMember.Role.LEADER,
        )
        .first()
    )

    leader = None

    if membership is not None:
        leader = (
            get_user_model().objects
            .select_for_update()
            .filter(
                pk=membership.worker_id,
                role="field_worker",
                is_active=True,
                worker_service_id=service_id,
            )
            .first()
        )

    if leader is None:
        raise ValidationError(
            {
                "team": (
                    "الفريق المحدد لا يملك قائدًا نشطًا "
                    "يتبع الخدمة."
                ),
            }
        )

    from .team_availability import ensure_team_available

    ensure_team_available(team.pk)

    return team, leader


def validate_new_binding(order):
    """التحقق عند إنشاء الإسناد أو تغيير الفريق أو المسؤول."""

    if not order.team_id:
        raise ValidationError(
            {
                "team": (
                    "اختر فريق الصيانة المسؤول عن أمر العمل."
                ),
            }
        )

    team = order.team

    if not team.is_active or not team.service.is_active:
        raise ValidationError(
            {
                "team": "الفريق أو الخدمة غير مفعّل.",
            }
        )

    if order.complaint_id:
        if team.service_id != order.complaint.service_id:
            raise ValidationError(
                {
                    "team": (
                        "يجب أن تكون خدمة الفريق "
                        "مطابقة لخدمة البلاغ."
                    ),
                }
            )

    leader = team.leader

    if (
        leader is None
        or not leader.is_active
        or leader.role != "field_worker"
        or leader.worker_service_id != team.service_id
    ):
        raise ValidationError(
            {
                "team": (
                    "يجب أن يكون للفريق قائد نشط "
                    "يتبع خدمته."
                ),
            }
        )

    if order.assigned_to_id != leader.pk:
        raise ValidationError(
            {
                "assigned_to": (
                    "المسؤول عن أمر العمل يجب أن يكون "
                    "قائد الفريق المختار."
                ),
            }
        )


def visible_work_orders(user):
    """الأوامر التي يستطيع العامل مشاهدتها بحسب عضوية فريقه."""

    if (
        not user.is_authenticated
        or not user.is_active
        or user.role != "field_worker"
    ):
        return WorkOrder.objects.none()

    memberships = MaintenanceTeamMember.objects.filter(
        team_id=OuterRef("team_id"),
        worker_id=user.pk,
    )

    leader_memberships = memberships.filter(
        role=MaintenanceTeamMember.Role.LEADER,
    )

    return (
        WorkOrder.objects
        .annotate(
            is_team_member=Exists(memberships),
            is_current_team_leader=Exists(
                leader_memberships,
            ),
        )
        .filter(
            Q(
                team__isnull=False,
                is_team_member=True,
            )
            | Q(
                team__isnull=True,
                assigned_to_id=user.pk,
            )
        )
        .annotate(
            can_manage_order=Case(
                When(
                    team__isnull=True,
                    assigned_to_id=user.pk,
                    then=Value(True),
                ),
                When(
                    assigned_to_id=user.pk,
                    is_current_team_leader=True,
                    team__is_active=True,
                    team__service__is_active=True,
                    team__service_id=F(
                        "complaint__service_id"
                    ),
                    team__service_id__exact=(
                        user.worker_service_id
                    ),
                    then=Value(True),
                ),
                default=Value(False),
                output_field=BooleanField(),
            )
        )
        .select_related(
            "team",
            "team__service",
            "assigned_to",
            "assigned_by",
            "complaint",
            "complaint__service",
            "complaint__category",
            "complaint__asset",
            "complaint__neighborhood",
        )
    )


def lock_manageable_order(user, order_id):
    """قفل المهمة والتحقق من صلاحية قائدها."""

    from .queue_services import lock_assignment_service

    snapshot = get_object_or_404(
        visible_work_orders(user),
        pk=order_id,
    )

    service_id = snapshot.complaint.service_id

    lock_assignment_service(
        service_id,
        require_active=False,
    )

    order = get_object_or_404(
        visible_work_orders(user)
        .select_for_update(of=("self",)),
        pk=order_id,
    )

    if order.complaint.service_id != service_id:
        raise ValidationError(
            "تغيرت خدمة البلاغ. حدّث الصفحة وأعد المحاولة."
        )

    if order.team_id:
        team = (
            MaintenanceTeam.objects
            .select_for_update()
            .get(pk=order.team_id)
        )

        order.team = team

        allowed = (
            team.is_active
            and team.service.is_active
            and team.service_id == order.complaint.service_id
            and team.service_id == user.worker_service_id
            and order.assigned_to_id == user.pk
            and MaintenanceTeamMember.objects.filter(
                team_id=team.pk,
                worker_id=user.pk,
                role=MaintenanceTeamMember.Role.LEADER,
            ).exists()
        )

    else:
        # الإسنادات الفردية القديمة تبقى خاصة بمستلمها.
        allowed = order.assigned_to_id == user.pk

    if not allowed:
        raise PermissionDenied(
            "تحديث تنفيذ أمر العمل متاح "
            "لقائد الفريق المسؤول فقط."
        )

    return order
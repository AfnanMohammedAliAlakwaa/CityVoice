from django import template

from maintenance.models import MaintenanceTeamMember
from maintenance.team_operations import eligible_teams


register = template.Library()


@register.simple_tag
def eligible_maintenance_teams(order):
    return eligible_teams(
        order.complaint.service_id,
    ).exclude(
        pk=order.team_id,
    )


@register.inclusion_tag(
    "maintenance/_worker_teams.html",
    takes_context=True,
)
def worker_team_identity(context):
    request = context.get("request")
    user = getattr(request, "user", None)

    memberships = []

    if (
        user is not None
        and user.is_authenticated
        and user.is_active
        and getattr(user, "role", "") == "field_worker"
    ):
        memberships = (
            MaintenanceTeamMember.objects
            .filter(
                worker_id=user.pk,
            )
            .select_related(
                "team",
                "team__service",
            )
            .order_by(
                "team__name",
                "pk",
            )
        )

    return {
        "team_memberships": memberships,
    }
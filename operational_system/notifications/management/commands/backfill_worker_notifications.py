from django.core.management.base import (
    BaseCommand,
    CommandError,
)
from django.db import transaction

from maintenance.models import WorkOrder
from notifications.work_order_services import (
    notify_work_order_event,
)


class Command(BaseCommand):
    help = (
        "Create missing notifications "
        "for one work order's current saved state."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--order",
            type=int,
            required=True,
        )

    @transaction.atomic
    def handle(self, *args, **options):
        try:
            order = (
                WorkOrder.objects
                .select_for_update(of=("self",))
                .select_related(
                    "assigned_to",
                    "assigned_by",
                )
                .get(pk=options["order"])
            )

        except WorkOrder.DoesNotExist as error:
            raise CommandError(
                "أمر العمل غير موجود."
            ) from error

        event = {
            WorkOrder.Status.ASSIGNED: "assigned",
            WorkOrder.Status.ACCEPTED: "accepted",
            WorkOrder.Status.IN_PROGRESS: "started",
            WorkOrder.Status.COMPLETED: "completed",
            WorkOrder.Status.CANCELLED: "cancelled",
        }.get(order.status)

        if event is None:
            raise CommandError(
                "حالة أمر العمل غير مدعومة."
            )

        if event in {"accepted", "started", "completed"}:
            actor = order.assigned_to
        else:
            actor = order.assigned_by

        if event == "cancelled":
            actor = None

        count = notify_work_order_event(
            order,
            event,
            actor=actor,
            acknowledge_actor=False,
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"Order WO-{order.pk:06d}: "
                f"{event}; new notifications: {count}"
            )
        )
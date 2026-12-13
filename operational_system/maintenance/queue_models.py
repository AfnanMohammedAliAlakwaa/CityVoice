from django.conf import settings
from django.db import models


class WorkOrderQueueEntry(models.Model):
    class Status(models.TextChoices):
        WAITING = "waiting", "بانتظار توفر فريق"
        ASSIGNED = "assigned", "تم الإسناد"
        CANCELLED = "cancelled", "ملغي"

    complaint = models.ForeignKey(
        "complaints.Complaint",
        on_delete=models.CASCADE,
        related_name="assignment_queue_entries",
        verbose_name="البلاغ",
    )

    service = models.ForeignKey(
        "municipal_services.MunicipalService",
        on_delete=models.PROTECT,
        related_name="work_order_queue_entries",
        verbose_name="الخدمة",
    )

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="requested_work_order_queue_entries",
        verbose_name="طلب الإسناد بواسطة",
    )

    instructions = models.TextField(
        blank=True,
        verbose_name="تعليمات التنفيذ",
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.WAITING,
        verbose_name="حالة طلب الإسناد",
    )

    work_order = models.OneToOneField(
        "maintenance.WorkOrder",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="queue_entry",
        verbose_name="أمر العمل الناتج",
    )

    status_note = models.TextField(
        blank=True,
        verbose_name="ملاحظة معالجة الطلب",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="تاريخ الدخول إلى الانتظار",
    )

    processed_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="تاريخ معالجة الطلب",
    )

    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name="آخر تحديث",
    )

    class Meta:
        ordering = ["created_at", "pk"]

        verbose_name = "طلب إسناد منتظر"
        verbose_name_plural = "قائمة انتظار الإسناد"

        indexes = [
            models.Index(
                fields=[
                    "service",
                    "status",
                    "created_at",
                    "id",
                ],
                name="maintenance_queue_next_idx",
            ),
        ]

        constraints = [
            # طلب انتظار نشط واحد فقط لكل بلاغ.
            models.UniqueConstraint(
                fields=["complaint"],
                condition=models.Q(status="waiting"),
                name="maintenance_one_waiting_request",
            ),

            # التحقق من اتساق حالة الطلب وبيانات معالجته.
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status="waiting",
                        work_order__isnull=True,
                        processed_at__isnull=True,
                    )
                    | models.Q(
                        status="assigned",
                        work_order__isnull=False,
                        processed_at__isnull=False,
                    )
                    | models.Q(
                        status="cancelled",
                        work_order__isnull=True,
                        processed_at__isnull=False,
                    )
                ),
                name="maintenance_queue_state_valid",
            ),
        ]

    def __str__(self):
        return (
            f"{self.complaint}"
            f" — {self.get_status_display()}"
        )
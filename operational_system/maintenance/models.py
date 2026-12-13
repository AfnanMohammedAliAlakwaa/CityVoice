from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class MaintenanceTeam(models.Model):
    name = models.CharField(
        max_length=120,
        verbose_name="اسم الفريق",
    )

    service = models.ForeignKey(
        "municipal_services.MunicipalService",
        on_delete=models.PROTECT,
        related_name="maintenance_teams",
        verbose_name="الخدمة",
    )

    members = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        through="MaintenanceTeamMember",
        related_name="maintenance_teams",
        blank=True,
        verbose_name="أعضاء الفريق",
    )

    is_active = models.BooleanField(
        default=True,
        verbose_name="الفريق مفعّل",
    )

    notes = models.TextField(
        blank=True,
        verbose_name="ملاحظات",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="تاريخ الإنشاء",
    )

    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name="آخر تحديث",
    )

    @property
    def leader(self):
        membership = (
            self.memberships
            .select_related("worker")
            .filter(role="leader")
            .first()
        )

        return membership.worker if membership else None

    def clean(self):
        super().clean()

        # يمنع تغيير خدمة الفريق إلى خدمة لا يتبعها أعضاؤه.
        if self.pk and self.service_id:
            incompatible_members = self.memberships.exclude(
                worker__worker_service_id=self.service_id,
            )

            if incompatible_members.exists():
                raise ValidationError(
                    {
                        "service": (
                            "يوجد أعضاء لا يتبعون هذه الخدمة. "
                            "عدّل عضويات الفريق قبل تغيير خدمته."
                        )
                    }
                )

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} — {self.service.name_ar}"

    class Meta:
        ordering = [
            "service__name_ar",
            "name",
        ]

        verbose_name = "فريق صيانة"
        verbose_name_plural = "فرق الصيانة"

        constraints = [
            models.UniqueConstraint(
                fields=["service", "name"],
                name="maintenance_unique_team_name",
            ),
        ]


class MaintenanceTeamMember(models.Model):
    class Role(models.TextChoices):
        LEADER = "leader", "قائد الفريق"
        MEMBER = "member", "عضو الفريق"

    team = models.ForeignKey(
        MaintenanceTeam,
        on_delete=models.CASCADE,
        related_name="memberships",
        verbose_name="الفريق",
    )

    worker = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="maintenance_team_memberships",
        limit_choices_to={
            "role": "field_worker",
        },
        verbose_name="عامل الصيانة",
    )

    role = models.CharField(
        max_length=10,
        choices=Role.choices,
        default=Role.MEMBER,
        verbose_name="الدور داخل الفريق",
    )

    joined_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="تاريخ الانضمام",
    )

    def clean(self):
        super().clean()

        if not self.worker_id:
            return

        worker = self.worker

        if worker.role != "field_worker":
            raise ValidationError(
                {
                    "worker": (
                        "يجب اختيار مستخدم بدور عامل صيانة."
                    )
                }
            )

        if not worker.is_active:
            raise ValidationError(
                {
                    "worker": (
                        "حساب عامل الصيانة غير مفعّل."
                    )
                }
            )

        if self.team_id:
            if worker.worker_service_id != self.team.service_id:
                raise ValidationError(
                    {
                        "worker": (
                            "يجب أن تكون خدمة العامل "
                            "مطابقة لخدمة الفريق."
                        )
                    }
                )

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return (
            f"{self.worker} — "
            f"{self.team.name} — "
            f"{self.get_role_display()}"
        )

    class Meta:
        ordering = [
            "team__name",
            "role",
            "worker__username",
        ]

        verbose_name = "عضوية فريق صيانة"
        verbose_name_plural = "عضويات فرق الصيانة"

        constraints = [
            # يمنع إضافة العامل مرتين إلى الفريق نفسه.
            models.UniqueConstraint(
                fields=["team", "worker"],
                name="maintenance_unique_team_member",
            ),

            # يسمح بقائد واحد كحد أقصى لكل فريق.
            models.UniqueConstraint(
                fields=["team"],
                condition=models.Q(role="leader"),
                name="maintenance_one_team_leader",
            ),
        ]


class WorkOrder(models.Model):
    class Status(models.TextChoices):
        ASSIGNED = "assigned", "تم الإسناد"
        ACCEPTED = "accepted", "تم قبول المهمة"
        IN_PROGRESS = "in_progress", "قيد التنفيذ"
        COMPLETED = "completed", "مكتمل"
        CANCELLED = "cancelled", "ملغي"

    class CompletionResult(models.TextChoices):
        REPAIRED = "repaired", "تم الإصلاح بالكامل"
        PARTIALLY_REPAIRED = (
            "partially_repaired",
            "تم الإصلاح جزئيًا",
        )
        NOT_REPAIRED = "not_repaired", "تعذر الإصلاح"

    class AssetConditionAfter(models.TextChoices):
        GOOD = "good", "جيدة"
        FAIR = "fair", "مقبولة"
        POOR = "poor", "سيئة"
        CRITICAL = "critical", "حرجة"

    complaint = models.OneToOneField(
        "complaints.Complaint",
        on_delete=models.CASCADE,
        related_name="work_order",
        verbose_name="البلاغ",
    )

    team = models.ForeignKey(
        MaintenanceTeam,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="work_orders",
        verbose_name="فريق الصيانة",
    )

    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="assigned_work_orders",
        limit_choices_to={
            "role": "field_worker",
        },
        verbose_name="العامل الميداني",
    )

    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="issued_work_orders",
        limit_choices_to={
            "role__in": [
                "municipal_employee",
                "municipal_manager",
            ]
        },
        verbose_name="تم الإسناد بواسطة",
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ASSIGNED,
        verbose_name="حالة أمر العمل",
    )

    instructions = models.TextField(
        blank=True,
        verbose_name="تعليمات التنفيذ",
    )

    scheduled_for = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="موعد التنفيذ",
    )

    accepted_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="تاريخ قبول المهمة",
    )

    started_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="تاريخ بدء التنفيذ",
    )

    completed_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="تاريخ إكمال المهمة",
    )

    completion_result = models.CharField(
        max_length=30,
        choices=CompletionResult.choices,
        blank=True,
        verbose_name="نتيجة الصيانة",
    )

    asset_condition_after = models.CharField(
        max_length=20,
        choices=AssetConditionAfter.choices,
        blank=True,
        verbose_name="الحالة الفنية بعد الصيانة",
    )

    completion_notes = models.TextField(
        blank=True,
        verbose_name="ملاحظات الإنجاز",
    )

    completion_photo = models.ImageField(
        upload_to="maintenance/completed/%Y/%m/",
        null=True,
        blank=True,
        verbose_name="صورة بعد الإنجاز",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="تاريخ إنشاء أمر العمل",
    )

    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name="آخر تحديث",
    )

    def clean(self):
        super().clean()

        if (
            self.assigned_to_id
            and self.assigned_to.role != "field_worker"
        ):
            raise ValidationError(
                {
                    "assigned_to": (
                        "يجب إسناد أمر العمل إلى مستخدم "
                        "بدور عامل صيانة."
                    )
                }
            )

        if (
            self.assigned_by_id
            and self.assigned_by.role
            not in [
                "municipal_employee",
                "municipal_manager",
            ]
        ):
            raise ValidationError(
                {
                    "assigned_by": (
                        "يجب أن يكون مُصدر أمر العمل "
                        "موظفًا أو مديرًا بالبلدية."
                    )
                }
            )

        if self.team_id and self.complaint_id:
            if self.team.service_id != self.complaint.service_id:
                raise ValidationError(
                    {
                        "team": (
                            "يجب أن تكون خدمة الفريق "
                            "مطابقة لخدمة البلاغ."
                        )
                    }
                )
                
                # التحقق عند إنشاء الإسناد أو تغيير الفريق أو المسؤول.
        binding_changed = (
            not self.pk
            or not type(self).objects.filter(
                pk=self.pk,
                team_id=self.team_id,
                assigned_to_id=self.assigned_to_id,
                complaint_id=self.complaint_id,
            ).exists()
        )

        if binding_changed:
            from .team_operations import validate_new_binding

            validate_new_binding(self)    

        if self.status == self.Status.COMPLETED:
            completion_errors = {}

            if not self.completion_notes.strip():
                completion_errors["completion_notes"] = (
                    "أضف ملاحظات الإنجاز قبل إكمال أمر العمل."
                )

            if not self.completion_result:
                completion_errors["completion_result"] = (
                    "حدد نتيجة الصيانة قبل إكمال أمر العمل."
                )

            if not self.asset_condition_after:
                completion_errors["asset_condition_after"] = (
                    "حدد الحالة الفنية بعد الصيانة."
                )

            if completion_errors:
                raise ValidationError(completion_errors)

    def save(self, *args, **kwargs):
        now = timezone.now()

        if (
            self.status == self.Status.ACCEPTED
            and self.accepted_at is None
        ):
            self.accepted_at = now

        if (
            self.status == self.Status.IN_PROGRESS
            and self.started_at is None
        ):
            self.started_at = now

        if (
            self.status == self.Status.COMPLETED
            and self.completed_at is None
        ):
            self.completed_at = now

        super().save(*args, **kwargs)

        complaint_status = None

        if self.status in [
            self.Status.ASSIGNED,
            self.Status.ACCEPTED,
        ]:
            complaint_status = "assigned"

        elif self.status == self.Status.IN_PROGRESS:
            complaint_status = "in_progress"

        elif self.status == self.Status.COMPLETED:
            if self.completion_result in {
                self.CompletionResult.PARTIALLY_REPAIRED,
                self.CompletionResult.NOT_REPAIRED,
            }:
                complaint_status = "under_review"
            else:
                # يحافظ على سلوك السجلات القديمة المكتملة
                # التي لا تحتوي على نتيجة صيانة محفوظة.
                complaint_status = "resolved"

        if (
            complaint_status
            and self.complaint.status != complaint_status
        ):
            self.complaint.status = complaint_status

            self.complaint.save(
                update_fields=[
                    "status",
                    "updated_at",
                ]
            )

    def __str__(self):
        return (
            f"أمر عمل "
            f"{self.complaint.reference_number} "
            f"- {self.get_status_display()}"
        )

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "أمر عمل"
        verbose_name_plural = "أوامر العمل"


class WorkOrderAssignmentHistory(models.Model):
    work_order = models.ForeignKey(
        WorkOrder,
        on_delete=models.CASCADE,
        related_name="assignment_history",
        verbose_name="أمر العمل",
    )

    previous_assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="previous_work_order_assignments",
        limit_choices_to={
            "role": "field_worker",
        },
        verbose_name="قائد الفريق السابق",
    )

    new_assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="new_work_order_assignments",
        limit_choices_to={
            "role": "field_worker",
        },
        verbose_name="قائد الفريق الجديد",
    )

    reassigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="work_order_reassignments",
        limit_choices_to={
            "role__in": [
                "municipal_employee",
                "municipal_manager",
            ]
        },
        verbose_name="أعيد الإسناد بواسطة",
    )

    reason = models.TextField(
        verbose_name="سبب إعادة الإسناد",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="تاريخ إعادة الإسناد",
    )

    def clean(self):
        super().clean()

        if (
            self.previous_assigned_to_id
            == self.new_assigned_to_id
        ):
            raise ValidationError(
                {
                    "new_assigned_to": (
                        "يجب اختيار قائد فريق مختلف."
                    )
                }
            )

    def __str__(self):
        return (
            f"{self.work_order} - "
            f"{self.previous_assigned_to} إلى "
            f"{self.new_assigned_to}"
        )

    class Meta:
        ordering = [
            "-created_at",
            "-pk",
        ]

        verbose_name = "سجل إعادة إسناد"
        verbose_name_plural = "سجل إعادة إسناد أوامر العمل"
        
        
        
        
        
from .queue_models import WorkOrderQueueEntry
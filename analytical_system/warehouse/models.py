from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


def nonnegative_checks(prefix, field_names):
    """السماح بالقيمة الفارغة ومنع المدد السالبة."""
    return [
        models.CheckConstraint(
            condition=(
                Q(**{f"{name}__isnull": True})
                | Q(**{f"{name}__gte": 0})
            ),
            name=f"{prefix}_{name}_nn",
        )
        for name in field_names
    ]


class SourceDimension(models.Model):
    id = models.BigAutoField(primary_key=True)
    is_current_source_record = models.BooleanField(default=True, db_index=True)
    data_quality_status = models.CharField(
        max_length=12, default="unchecked", db_index=True,
        choices=[("unchecked", "لم يُفحص"), ("clean", "سليم"), ("corrected", "صُحح بأمان"), ("warning", "يحتاج مراجعة")],
    )

    # رقم السجل في النظام التشغيلي.
    source_id = models.PositiveBigIntegerField(unique=True)

    source_updated_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    warehouse_updated_at = models.DateTimeField(
        default=timezone.now,
    )

    class Meta:
        abstract = True


class DimDate(models.Model):
    # مثال: 20261116
    date_key = models.PositiveIntegerField(primary_key=True)

    full_date = models.DateField(unique=True)
    year = models.PositiveSmallIntegerField(db_index=True)

    quarter = models.PositiveSmallIntegerField(
        validators=[
            MinValueValidator(1),
            MaxValueValidator(4),
        ],
    )

    month = models.PositiveSmallIntegerField(
        validators=[
            MinValueValidator(1),
            MaxValueValidator(12),
        ],
    )

    month_name_ar = models.CharField(max_length=20)

    day = models.PositiveSmallIntegerField(
        validators=[
            MinValueValidator(1),
            MaxValueValidator(31),
        ],
    )

    # الاثنين = 1، والأحد = 7.
    weekday = models.PositiveSmallIntegerField(
        validators=[
            MinValueValidator(1),
            MaxValueValidator(7),
        ],
    )

    weekday_name_ar = models.CharField(max_length=20)

    # مثال: 2026-11
    year_month = models.CharField(
        max_length=7,
        db_index=True,
    )

    def __str__(self):
        return self.full_date.isoformat()

    class Meta:
        db_table = "dw_dim_date"
        ordering = ["date_key"]
        verbose_name = "بُعد التاريخ"


class DimServiceCategory(SourceDimension):
    # source_id هو رقم تصنيف الخدمة في النظام التشغيلي.
    source_service_id = models.PositiveBigIntegerField(
        db_index=True,
    )

    service_name_ar = models.CharField(max_length=150)
    category_name_ar = models.CharField(max_length=150)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return (
            f"{self.service_name_ar}"
            f" — {self.category_name_ar}"
        )

    class Meta:
        db_table = "dw_dim_service_category"
        verbose_name = "بُعد الخدمة والتصنيف"


class DimLocation(SourceDimension):
    # source_id هو رقم الحي.
    # إحداثيات البلاغ نفسه محفوظة في FactComplaint.
    source_district_id = models.PositiveBigIntegerField(
        db_index=True,
    )

    district_name_ar = models.CharField(max_length=100)
    neighborhood_name_ar = models.CharField(max_length=100)
    boundary_source = models.CharField(
        max_length=20, default="unknown",
        choices=[("unknown", "غير محدد"), ("official", "رسمي"), ("generated", "مولد تقريبيًا")],
    )

    def __str__(self):
        return (
            f"{self.neighborhood_name_ar}"
            f" — {self.district_name_ar}"
        )

    class Meta:
        db_table = "dw_dim_location"
        verbose_name = "بُعد الحي والمديرية"


class DimAsset(SourceDimension):
    asset_code = models.CharField(
        max_length=50,
        unique=True,
    )

    name_ar = models.CharField(
        max_length=150,
        blank=True,
    )

    source_asset_type_id = models.PositiveBigIntegerField()
    asset_type_name_ar = models.CharField(max_length=100)

    source_service_id = models.PositiveBigIntegerField(
        db_index=True,
    )

    current_status_code = models.CharField(
        max_length=30,
        blank=True,
    )

    # الحالة الحالية؛ تختلف عن ملاحظات الحالة التاريخية في FactAssetCondition.
    current_condition = models.ForeignKey(
        "DimAssetCondition",
        on_delete=models.PROTECT,
        db_column="current_condition_code",
        null=True,
        blank=True,
        related_name="current_assets",
    )

    def __str__(self):
        name = self.name_ar or self.asset_type_name_ar
        return f"{self.asset_code} — {name}"

    class Meta:
        db_table = "dw_dim_asset"
        verbose_name = "بُعد الأصل البلدي"


class DimPriority(models.Model):
    code = models.CharField(
        max_length=10,
        primary_key=True,
    )

    name_ar = models.CharField(max_length=30)
    sort_order = models.PositiveSmallIntegerField()

    def __str__(self):
        return self.name_ar

    class Meta:
        db_table = "dw_dim_priority"
        ordering = ["sort_order"]
        verbose_name = "بُعد الأولوية"


class DimComplaintStatus(models.Model):
    code = models.CharField(
        max_length=20,
        primary_key=True,
    )

    name_ar = models.CharField(max_length=50)
    sort_order = models.PositiveSmallIntegerField()

    def __str__(self):
        return self.name_ar

    class Meta:
        db_table = "dw_dim_complaint_status"
        ordering = ["sort_order"]
        verbose_name = "بُعد حالة البلاغ"


class DimWorkOrderStatus(models.Model):
    code = models.CharField(
        max_length=20,
        primary_key=True,
    )

    name_ar = models.CharField(max_length=50)
    sort_order = models.PositiveSmallIntegerField()

    def __str__(self):
        return self.name_ar

    class Meta:
        db_table = "dw_dim_work_order_status"
        ordering = ["sort_order"]
        verbose_name = "بُعد حالة أمر العمل"


class DimFieldWorker(SourceDimension):
    # يمثل assigned_to الموجود في أوامر العمل.
    worker_label = models.CharField(max_length=320)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.worker_label

    class Meta:
        db_table = "dw_dim_field_worker"
        verbose_name = "بُعد العامل الميداني أو قائد الفريق"


class DimMaintenanceTeam(SourceDimension):
    """فريق من المصدر؛ لا نستنتج فريق المهام القديمة من عضوية القائد الحالية."""

    name_ar = models.CharField(max_length=150)
    source_service_id = models.PositiveBigIntegerField(db_index=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name_ar

    class Meta:
        db_table = "dw_dim_maintenance_team"
        verbose_name = "بُعد فريق الصيانة"


class DimCompletionResult(models.Model):
    class Code(models.TextChoices):
        REPAIRED = "repaired", "تم الإصلاح بالكامل"
        PARTIALLY_REPAIRED = "partially_repaired", "تم الإصلاح جزئيًا"
        NOT_REPAIRED = "not_repaired", "تعذر الإصلاح"

    code = models.CharField(max_length=30, primary_key=True, choices=Code.choices)
    name_ar = models.CharField(max_length=50)
    sort_order = models.PositiveSmallIntegerField()

    def __str__(self):
        return self.name_ar

    class Meta:
        db_table = "dw_dim_completion_result"
        ordering = ["sort_order"]
        verbose_name = "بُعد نتيجة الصيانة"
        constraints = [
            models.CheckConstraint(
                condition=Q(code__in=["repaired", "partially_repaired", "not_repaired"]),
                name="dw_dcr_known_code",
            ),
        ]


class DimAssetCondition(models.Model):
    class Code(models.TextChoices):
        UNKNOWN = "unknown", "غير محددة"
        GOOD = "good", "جيدة"
        FAIR = "fair", "مقبولة"
        POOR = "poor", "سيئة"
        CRITICAL = "critical", "حرجة"

    code = models.CharField(max_length=20, primary_key=True, choices=Code.choices)
    name_ar = models.CharField(max_length=30)
    # ترتيب للعرض فقط؛ ليس درجة هندسية لحساب متوسط الحالة الفنية.
    sort_order = models.PositiveSmallIntegerField()

    def __str__(self):
        return self.name_ar

    class Meta:
        db_table = "dw_dim_asset_condition"
        ordering = ["sort_order"]
        verbose_name = "بُعد الحالة الفنية للأصل"
        constraints = [
            models.CheckConstraint(
                condition=Q(code__in=["unknown", "good", "fair", "poor", "critical"]),
                name="dw_dac_known_code",
            ),
        ]


class ETLRun(models.Model):
    class Status(models.TextChoices):
        RUNNING = "running", "قيد التنفيذ"
        SUCCEEDED = "succeeded", "نجح"
        FAILED = "failed", "فشل"

    id = models.BigAutoField(primary_key=True)

    pipeline_name = models.CharField(
        max_length=100,
        default="cityvoice_to_dw",
    )

    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.RUNNING,
    )

    started_at = models.DateTimeField(
        default=timezone.now,
    )

    finished_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    watermarks_before = models.JSONField(
        default=dict,
        blank=True,
    )

    watermarks_after = models.JSONField(
        default=dict,
        blank=True,
    )

    source_cutoff_at = models.DateTimeField(
        default=timezone.now,
    )

    rows_extracted = models.PositiveIntegerField(default=0)
    rows_loaded = models.PositiveIntegerField(default=0)
    rows_rejected = models.PositiveIntegerField(default=0)

    error_summary = models.TextField(blank=True)

    def __str__(self):
        return (
            f"{self.pipeline_name} #{self.pk}"
            f" — {self.get_status_display()}"
        )

    class Meta:
        db_table = "dw_etl_run"
        ordering = ["-started_at", "-pk"]
        verbose_name = "تشغيل نقل البيانات"

        indexes = [
            models.Index(
                fields=["pipeline_name", "status"],
                name="dw_etl_pipeline_status_idx",
            ),
        ]


class WarehouseFact(models.Model):
    id = models.BigAutoField(primary_key=True)

    # True فقط للسجلات الصالحة في آخر لقطة ETL ناجحة.
    # السجلات المحذوفة/غير الصالحة تُحفظ للأرشيف وتُستبعد من التحليل الجاري.
    is_current_source_record = models.BooleanField(default=True, db_index=True)
    data_quality_status = models.CharField(
        max_length=12, default="unchecked", db_index=True,
        choices=[("unchecked", "لم يُفحص"), ("clean", "سليم"), ("corrected", "صُحح بأمان"), ("warning", "يحتاج مراجعة")],
    )

    source_id = models.PositiveBigIntegerField(
        unique=True,
    )

    source_updated_at = models.DateTimeField()

    warehouse_updated_at = models.DateTimeField(
        default=timezone.now,
    )

    last_etl_run = models.ForeignKey(
        ETLRun,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        abstract = True


class FactComplaint(WarehouseFact):
    """صف واحد لكل بلاغ، يجري تحديثه عند نقل البيانات."""

    reference_number = models.CharField(
        max_length=25,
        unique=True,
    )

    service_category = models.ForeignKey(
        DimServiceCategory,
        on_delete=models.PROTECT,
        related_name="complaints",
    )

    location = models.ForeignKey(
        DimLocation,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="complaints",
    )

    asset = models.ForeignKey(
        DimAsset,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="complaints",
    )

    # الأولوية الحالية.
    priority = models.ForeignKey(
        DimPriority,
        on_delete=models.PROTECT,
        related_name="complaints",
    )

    # تُملأ من اقتراح محفوظ فعليًا في المصدر.
    suggested_priority = models.ForeignKey(
        DimPriority,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="suggested_complaints",
    )

    # تُملأ من اعتماد موظف محفوظ فعليًا في المصدر.
    confirmed_priority = models.ForeignKey(
        DimPriority,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="confirmed_complaints",
    )

    priority_changed = models.BooleanField(
        null=True,
        blank=True,
    )

    status = models.ForeignKey(
        DimComplaintStatus,
        on_delete=models.PROTECT,
        related_name="complaints",
    )

    submitted_date = models.ForeignKey(
        DimDate,
        on_delete=models.PROTECT,
        related_name="submitted_complaints",
    )

    submitted_at = models.DateTimeField(db_index=True)

    latitude = models.DecimalField(
        max_digits=10,
        decimal_places=7,
        null=True,
        blank=True,
        validators=[
            MinValueValidator(-90),
            MaxValueValidator(90),
        ],
    )

    longitude = models.DecimalField(
        max_digits=10,
        decimal_places=7,
        null=True,
        blank=True,
        validators=[
            MinValueValidator(-180),
            MaxValueValidator(180),
        ],
    )

    has_photo = models.BooleanField(default=False)

    # وقت أول مراجعة موثقة.
    first_reviewed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    # الفرق بالدقائق بين التقديم وأول مراجعة.
    first_response_minutes = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )

    # أول إغلاق منفصل عن أول حل.
    first_closed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    first_closed_date = models.ForeignKey(
        DimDate,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="first_closed_complaints",
    )

    first_resolved_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    first_resolved_date = models.ForeignKey(
        DimDate,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="first_resolved_complaints",
    )

    first_resolution_minutes = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )

    # البلاغ غير المقيّم تبقى قيمة تقييمه NULL.
    feedback_source_id = models.PositiveBigIntegerField(
        unique=True,
        null=True,
        blank=True,
    )

    feedback_rating = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[
            MinValueValidator(1),
            MaxValueValidator(5),
        ],
    )

    feedback_date = models.ForeignKey(
        DimDate,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="rated_complaints",
    )

    feedback_created_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    feedback_source_updated_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    feedback_comment = models.TextField(blank=True, max_length=1000)
    # NULL means queue evidence was quarantined; it does not mean no waiting.
    is_waiting_for_team = models.BooleanField(default=False, null=True, blank=True, db_index=True)
    queue_metrics_complete = models.BooleanField(default=False)
    history_metrics_complete = models.BooleanField(default=False)
    feedback_quality_status = models.CharField(max_length=12, default="unchecked")
    spatial_quality_status = models.CharField(max_length=12, default="unchecked", db_index=True)
    active_queue_source_id = models.PositiveBigIntegerField(null=True, blank=True, unique=True)
    active_queue_entered_at = models.DateTimeField(null=True, blank=True)
    queue_request_count = models.PositiveIntegerField(default=0, null=True, blank=True)
    queue_assigned_count = models.PositiveIntegerField(default=0, null=True, blank=True)
    queue_cancelled_count = models.PositiveIntegerField(default=0, null=True, blank=True)
    # مجموع مدد الطلبات المنتهية، منفصلة حسب الإسناد أو الإلغاء؛ NULL عند عدم وجودها.
    queue_assigned_wait_minutes = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0)])
    queue_cancelled_wait_minutes = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0)])
    queue_source_updated_at = models.DateTimeField(null=True, blank=True)


    def __str__(self):
        return self.reference_number

    class Meta:
        db_table = "dw_fact_complaint"
        verbose_name = "حقيقة البلاغ"

        indexes = [
            models.Index(
                fields=["submitted_date", "service_category"],
                name="dw_fc_date_service_idx",
            ),
        ]

        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(feedback_rating__isnull=True)
                    | Q(
                        feedback_rating__gte=1,
                        feedback_rating__lte=5,
                    )
                ),
                name="dw_fc_rating_1_to_5",
            ),
            models.CheckConstraint(
                condition=(
                    Q(latitude__isnull=True)
                    | Q(latitude__gte=-90, latitude__lte=90)
                ),
                name="dw_fc_latitude_range",
            ),
            models.CheckConstraint(
                condition=(
                    Q(longitude__isnull=True)
                    | Q(longitude__gte=-180, longitude__lte=180)
                ),
                name="dw_fc_longitude_range",
            ),
            models.CheckConstraint(
                condition=(
                    Q(first_resolved_at__isnull=True)
                    | Q(first_resolved_at__gte=F("submitted_at"))
                ),
                name="dw_fc_resolution_after_submit",
            ),
            models.CheckConstraint(
                condition=(
                    Q(first_reviewed_at__isnull=True)
                    | Q(first_reviewed_at__gte=F("submitted_at"))
                ),
                name="dw_fc_review_after_submit",
            ),
            models.CheckConstraint(
                condition=(
                    Q(first_closed_at__isnull=True)
                    | Q(first_closed_at__gte=F("submitted_at"))
                ),
                name="dw_fc_close_after_submit",
            ),
            models.CheckConstraint(
                condition=(
                    Q(priority_changed__isnull=True)
                    | (
                        Q(
                            suggested_priority__isnull=False,
                            confirmed_priority__isnull=False,
                        )
                        & (
                            Q(
                                priority_changed=False,
                                suggested_priority=F(
                                    "confirmed_priority"
                                ),
                            )
                            | (
                                Q(priority_changed=True)
                                & ~Q(
                                    suggested_priority=F(
                                        "confirmed_priority"
                                    )
                                )
                            )
                        )
                    )
                ),
                name="dw_fc_priority_change_valid",
            ),
        ] + nonnegative_checks(
            "dw_fc",
            [
                "first_resolution_minutes",
                "first_response_minutes",
                "queue_assigned_wait_minutes",
                "queue_cancelled_wait_minutes",
            ],
        )


class FactWorkOrder(WarehouseFact):
    """صف واحد لكل أمر عمل."""

    # أسماء متوافقة لمن يستخدم قوائم الأكواد في النماذج أو ETL.
    CompletionResult = DimCompletionResult.Code
    AssetConditionAfter = DimAssetCondition.Code

    source_complaint_id = models.PositiveBigIntegerField(
        unique=True,
    )

    complaint_reference = models.CharField(max_length=25)

    service_category = models.ForeignKey(
        DimServiceCategory,
        on_delete=models.PROTECT,
        related_name="work_orders",
    )

    location = models.ForeignKey(
        DimLocation,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="work_orders",
    )

    asset = models.ForeignKey(
        DimAsset,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="work_orders",
    )

    priority = models.ForeignKey(
        DimPriority,
        on_delete=models.PROTECT,
        related_name="work_orders",
    )

    status = models.ForeignKey(
        DimWorkOrderStatus,
        on_delete=models.PROTECT,
        related_name="work_orders",
    )

    worker = models.ForeignKey(
        DimFieldWorker,
        on_delete=models.PROTECT,
        related_name="work_orders",
    )

    # الفريق المسؤول في آخر حالة موثقة للأمر. تفاصيل الانتقالات تبقى في المصدر.
    team = models.ForeignKey(
        DimMaintenanceTeam,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="work_orders",
    )

    created_date = models.ForeignKey(
        DimDate,
        on_delete=models.PROTECT,
        related_name="created_work_orders",
    )

    accepted_date = models.ForeignKey(
        DimDate,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="accepted_work_orders",
    )

    started_date = models.ForeignKey(
        DimDate,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="started_work_orders",
    )

    completed_date = models.ForeignKey(
        DimDate,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="completed_work_orders",
    )

    created_at = models.DateTimeField(db_index=True)

    scheduled_for = models.DateTimeField(
        null=True,
        blank=True,
    )

    accepted_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    started_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    completed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    completion_result = models.ForeignKey(
        DimCompletionResult,
        on_delete=models.PROTECT,
        db_column="completion_result",
        null=True,
        blank=True,
        related_name="work_orders",
    )

    asset_condition_after = models.ForeignKey(
        DimAssetCondition,
        on_delete=models.PROTECT,
        db_column="asset_condition_after",
        null=True,
        blank=True,
        related_name="work_orders",
    )

    has_completion_photo = models.BooleanField(default=False)

    reassignment_metrics_complete = models.BooleanField(default=False)
    reassignment_count = models.PositiveIntegerField(default=0, null=True, blank=True)

    complaint_source_updated_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    # من تقديم البلاغ إلى إنشاء أمر العمل.
    assignment_wait_minutes = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )

    last_assignment_at = models.DateTimeField(null=True, blank=True)
    acceptance_after_last_assignment_minutes = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0)],
    )

    # من إنشاء أمر العمل إلى قبوله، بما يشمل الانتظار عبر إعادة الإسناد.
    acceptance_wait_minutes = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )

    # من بدء التنفيذ إلى إكماله.
    execution_minutes = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )

    # من إنشاء أمر العمل إلى إكماله.
    work_order_cycle_minutes = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )

    def __str__(self):
        return (
            f"WO-{self.source_id:06d}"
            f" — {self.complaint_reference}"
        )

    class Meta:
        db_table = "dw_fact_work_order"
        verbose_name = "حقيقة أمر العمل"

        indexes = [
            models.Index(
                fields=["created_date", "service_category"],
                name="dw_fw_date_service_idx",
            ),
        ]

        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(accepted_at__isnull=True)
                    | Q(accepted_at__gte=F("created_at"))
                ),
                name="dw_fw_accept_after_create",
            ),
            models.CheckConstraint(
                condition=(
                    Q(started_at__isnull=True)
                    | Q(started_at__gte=F("created_at"))
                ),
                name="dw_fw_start_after_create",
            ),
            models.CheckConstraint(
                condition=(
                    Q(completed_at__isnull=True)
                    | Q(completed_at__gte=F("created_at"))
                ),
                name="dw_fw_complete_after_create",
            ),
            models.CheckConstraint(
                condition=(
                    Q(started_at__isnull=True)
                    | Q(accepted_at__isnull=True)
                    | Q(started_at__gte=F("accepted_at"))
                ),
                name="dw_fw_start_after_accept",
            ),
            models.CheckConstraint(
                condition=(
                    Q(completed_at__isnull=True)
                    | Q(started_at__isnull=True)
                    | Q(completed_at__gte=F("started_at"))
                ),
                name="dw_fw_complete_after_start",
            ),
        ] + nonnegative_checks(
            "dw_fw",
            [
                "assignment_wait_minutes",
                "acceptance_wait_minutes",
                "acceptance_after_last_assignment_minutes",
                "execution_minutes",
                "work_order_cycle_minutes",
            ],
        )


class FactAssetCondition(WarehouseFact):
    """ملاحظة حالة أصل بعد الصيانة مرتبطة بأمر عمل مكتمل."""

    # source_id الموروث هو رقم أمر العمل في المصدر.
    source_complaint_id = models.PositiveBigIntegerField(
        db_index=True,
    )

    asset = models.ForeignKey(
        DimAsset,
        on_delete=models.PROTECT,
        related_name="condition_observations",
    )

    service_category = models.ForeignKey(
        DimServiceCategory,
        on_delete=models.PROTECT,
        related_name="condition_observations",
    )

    location = models.ForeignKey(
        DimLocation,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="condition_observations",
    )

    worker = models.ForeignKey(
        DimFieldWorker,
        on_delete=models.PROTECT,
        related_name="condition_observations",
    )

    # الفريق وقت ملاحظة الحالة، وليس الفريق الحالي للقائد وقت تحميل ETL.
    team = models.ForeignKey(
        DimMaintenanceTeam,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="condition_observations",
    )

    observed_date = models.ForeignKey(
        DimDate,
        on_delete=models.PROTECT,
        related_name="condition_observations",
    )

    observed_at = models.DateTimeField(db_index=True)

    condition_after = models.ForeignKey(
        DimAssetCondition,
        on_delete=models.PROTECT,
        db_column="condition_after",
        related_name="condition_observations",
    )

    completion_result = models.ForeignKey(
        DimCompletionResult,
        on_delete=models.PROTECT,
        db_column="completion_result",
        null=True,
        blank=True,
        related_name="condition_observations",
    )

    class Meta:
        db_table = "dw_fact_asset_condition"
        verbose_name = "حقيقة ملاحظة حالة الأصل بعد الصيانة"

        indexes = [
            models.Index(
                fields=["asset", "observed_date"],
                name="dw_fac_asset_date_idx",
            ),
        ]

        constraints = [
            models.CheckConstraint(
                condition=Q(
                    condition_after__in=[
                        "good",
                        "fair",
                        "poor",
                        "critical",
                    ],
                ),
                name="dw_fac_valid_condition",
            ),
        ]


class ETLRejectedRecord(models.Model):
    id = models.BigAutoField(primary_key=True)

    run = models.ForeignKey(
        ETLRun,
        on_delete=models.CASCADE,
        related_name="rejected_records",
    )

    source_entity = models.CharField(max_length=60)

    source_record_id = models.CharField(
        max_length=80,
        blank=True,
    )

    reason_code = models.CharField(
        max_length=60,
        blank=True,
    )

    reason = models.TextField()

    record_data = models.JSONField(
        default=dict,
        blank=True,
    )

    created_at = models.DateTimeField(
        default=timezone.now,
    )

    class Meta:
        db_table = "dw_etl_rejected_record"
        ordering = ["-created_at", "-pk"]
        verbose_name = "سجل لم يُحمّل إلى المستودع"

class ETLDataQualityIssue(models.Model):
    """Administrative audit only: not a dimension and not a fact table."""
    id = models.BigAutoField(primary_key=True)
    run = models.ForeignKey(ETLRun, on_delete=models.CASCADE, related_name="quality_issues")
    source_entity = models.CharField(max_length=60)
    source_record_id = models.CharField(max_length=100, blank=True)
    rule_code = models.CharField(max_length=60, db_index=True)
    field_name = models.CharField(max_length=80, blank=True)
    severity = models.CharField(max_length=12, choices=[("info", "تصحيح"), ("warning", "تحذير"), ("error", "خطأ")])
    action = models.CharField(max_length=40)
    message = models.TextField()
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "dw_etl_data_quality_issue"
        ordering = ["run_id", "id"]
        verbose_name = "ملاحظة جودة نقل البيانات"

# Incremental state is separate from the retained ETL run history.
from .incremental_models import ETLIncrementalState  # noqa: E402,F401

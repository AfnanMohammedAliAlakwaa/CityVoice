import uuid

from django.conf import settings
from django.contrib.gis.db import models
from django.db import router
from django.utils import timezone

from locations.models import Neighborhood


class Complaint(models.Model):
    class Status(models.TextChoices):
        SUBMITTED = "submitted", "مُقدَّم"
        UNDER_REVIEW = "under_review", "قيد المراجعة"
        ASSIGNED = "assigned", "تم الإسناد"
        IN_PROGRESS = "in_progress", "قيد التنفيذ"
        RESOLVED = "resolved", "تم الحل"
        CLOSED = "closed", "مغلق"
        REJECTED = "rejected", "مرفوض"

    class Priority(models.TextChoices):
        LOW = "low", "منخفضة"
        MEDIUM = "medium", "متوسطة"
        HIGH = "high", "عالية"
        URGENT = "urgent", "عاجلة"

    reference_number = models.CharField(
        max_length=25,
        unique=True,
        editable=False,
        verbose_name="الرقم المرجعي",
    )

    citizen = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="complaints",
        verbose_name="المواطن",
    )

    service = models.ForeignKey(
        "municipal_services.MunicipalService",
        on_delete=models.PROTECT,
        related_name="complaints",
        verbose_name="الخدمة البلدية",
    )

    category = models.ForeignKey(
        "municipal_services.ServiceCategory",
        on_delete=models.PROTECT,
        related_name="complaints",
        verbose_name="تصنيف البلاغ",
    )

    asset = models.ForeignKey(
        "assets.MunicipalAsset",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="complaints",
        verbose_name="الأصل المرتبط",
    )

    neighborhood = models.ForeignKey(
        "locations.Neighborhood",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="complaints",
        verbose_name="الحي",
    )

    description = models.TextField(verbose_name="وصف البلاغ")

    photo = models.ImageField(
        upload_to="complaints/%Y/%m/",
        null=True,
        blank=True,
        verbose_name="صورة البلاغ",
    )

    location = models.PointField(srid=4326, verbose_name="موقع البلاغ")

    address = models.CharField(
        max_length=255,
        blank=True,
        verbose_name="العنوان",
    )

    priority = models.CharField(
        max_length=10,
        choices=Priority.choices,
        default=Priority.MEDIUM,
        verbose_name="الأولوية",
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.SUBMITTED,
        verbose_name="حالة البلاغ",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="تاريخ التقديم",
    )

    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name="آخر تحديث",
    )

    def detect_exact_asset_id(self, using=None):
        """ربط نقطة متطابقة تمامًا بأصل واحد من الخدمة نفسها فقط."""
        location = self.location
        if not self.service_id or location is None or location.empty:
            return None

        # الوصول للنموذج عبر العلاقة يتجنب الاستيراد الدائري بين التطبيقات.
        AssetModel = self._meta.get_field("asset").related_model
        matching_ids = list(
            AssetModel.objects.using(using)
            .filter(
                asset_type__service_id=self.service_id,
                asset_type__is_active=True,
                asset_type__service__is_active=True,
                location__equals=location,
            )
            .order_by("pk")
            .values_list("pk", flat=True)[:2]
        )

        # إذا اشترك أصلان في النقطة، يختار الموظف من القائمة الحالية.
        return matching_ids[0] if len(matching_ids) == 1 else None

    def detect_neighborhood_id(self, location, using=None):
        """تحديد الحي من حدود الأحياء النشطة، دون تخمين أقرب حي."""
        if location is None or location.empty:
            return None

        neighborhoods = Neighborhood.objects.using(using).filter(
            is_active=True,
            district__is_active=True,
            boundary__isnull=False,
        )

        # نعطي الأولوية للحي الذي تقع النقطة داخل حدوده.
        neighborhood_id = (
            neighborhoods.filter(boundary__contains=location)
            .order_by("pk")
            .values_list("pk", flat=True)
            .first()
        )
        if neighborhood_id is not None:
            return neighborhood_id

        # يشمل أيضًا النقاط الواقعة على خط حدود الحي.
        # عند الاشتراك في الحدود نختار أصغر pk لتكون النتيجة ثابتة.
        return (
            neighborhoods.filter(boundary__covers=location)
            .order_by("pk")
            .values_list("pk", flat=True)
            .first()
        )

    def save(
        self,
        force_insert=False,
        force_update=False,
        using=None,
        update_fields=None,
    ):
        using = using or router.db_for_write(type(self), instance=self)

        if update_fields is not None:
            update_fields = set(update_fields)
            # نحافظ على سلوك Django: القائمة الفارغة لا تحفظ شيئًا.
            if not update_fields:
                return
        elif not self._state.adding and using == self._state.db:
            # احترام الحقول المحملة عند استخدام only() أو defer().
            deferred_fields = self.get_deferred_fields()
            if deferred_fields:
                update_fields = {
                    field.attname
                    for field in self._meta.concrete_fields
                    if not field.primary_key
                    and not getattr(field, "generated", False)
                    and field.attname not in deferred_fields
                }

        if not self.reference_number:
            year = timezone.localdate().year
            short_code = uuid.uuid4().hex[:8].upper()
            self.reference_number = f"CV-{year}-{short_code}"
            if update_fields is not None:
                update_fields.add("reference_number")

        # لا نعيد حساب الحي عند تحديث الحالة وحدها مثلاً.
        # نحسبه عند الإنشاء والحفظ الكامل أو حفظ الموقع/الحي.
        if update_fields is None or update_fields.intersection(
            {"location", "neighborhood", "neighborhood_id"}
        ):
            location = self.location
            if update_fields is not None and "location" not in update_fields:
                # قد يكون الموقع في الذاكرة معدلاً لكنه غير مشمول بالحفظ؛
                # في هذه الحالة نعتمد الموقع المحفوظ في قاعدة البيانات.
                location = (
                    type(self).objects.using(using)
                    .values_list("location", flat=True)
                    .get(pk=self.pk)
                )

            self.neighborhood_id = self.detect_neighborhood_id(
                location,
                using=using,
            )
            if update_fields is not None:
                update_fields.add("neighborhood")

        # مرة واحدة عند إنشاء البلاغ فقط. لا نغيّر اختيار الموظف لاحقًا،
        # ولا نعيد ربط أصل اختار الموظف إزالته أثناء المراجعة.
        if self._state.adding and self.asset_id is None:
            self.asset_id = self.detect_exact_asset_id(using=using)
            if update_fields is not None and self.asset_id is not None:
                update_fields.add("asset")

        super().save(
            force_insert=force_insert,
            force_update=force_update,
            using=using,
            update_fields=update_fields,
        )

    def __str__(self):
        return f"{self.reference_number} - {self.get_status_display()}"

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "بلاغ"
        verbose_name_plural = "البلاغات"


class ComplaintHistory(models.Model):
    class Action(models.TextChoices):
        SUBMITTED = "submitted", "تقديم البلاغ"
        REVIEWED = "reviewed", "اعتماد المراجعة"
        UPDATED = "updated", "تعديل بيانات المراجعة"
        ASSIGNED = "assigned", "إسناد البلاغ"
        STATUS_CHANGED = "status_changed", "تغيير الحالة"

    complaint = models.ForeignKey(
        Complaint,
        on_delete=models.CASCADE,
        related_name="history",
        verbose_name="البلاغ",
    )

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="complaint_history_actions",
        verbose_name="منفذ الإجراء",
    )

    actor_name = models.CharField(
        max_length=320,
        blank=True,
        verbose_name="اسم منفذ الإجراء وقت التسجيل",
    )

    action = models.CharField(
        max_length=30,
        choices=Action.choices,
        verbose_name="نوع الإجراء",
    )

    notes = models.TextField(blank=True, verbose_name="تفاصيل الإجراء")

    changes = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="القيم قبل التعديل وبعده",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="تاريخ الإجراء",
    )

    def save(self, *args, **kwargs):
        # حفظ الاسم وقت إنشاء السجل حتى يبقى ظاهرًا إذا تغير الحساب أو حُذف.
        if self._state.adding and self.actor_id:
            full_name = self.actor.get_full_name().strip()
            username = self.actor.get_username()
            self.actor_name = (
                f"{full_name} — {username}" if full_name else username
            )

        super().save(*args, **kwargs)

    def __str__(self):
        return (
            f"{self.complaint.reference_number}"
            f" - {self.get_action_display()}"
        )

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "إجراء على بلاغ"
        verbose_name_plural = "سجل إجراءات البلاغات"

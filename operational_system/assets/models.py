import re

from django.contrib.gis.db import models
from django.db import transaction


ASSET_CODE_PREFIXES = {
    "الإنارة العامة": "LIGHT",
    "الطرق والأرصفة": "ROAD",
    "المياه والصرف الصحي": "WATER",
    "النظافة وإدارة النفايات": "WASTE",
}


class AssetType(models.Model):
    service = models.ForeignKey(
        "municipal_services.MunicipalService",
        on_delete=models.PROTECT,
        related_name="asset_types",
    )
    name_ar = models.CharField(
        max_length=100,
        verbose_name="نوع الأصل",
    )
    name_en = models.CharField(
        max_length=100,
        blank=True,
        verbose_name="الاسم بالإنجليزية",
    )
    is_active = models.BooleanField(
        default=True,
        verbose_name="نشط",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["service", "name_ar"]
        constraints = [
            models.UniqueConstraint(
                fields=["service", "name_ar"],
                name="unique_asset_type_per_service",
            )
        ]

    def __str__(self):
        return f"{self.name_ar} - {self.service.name_ar}"


class AssetCodeSequence(models.Model):
    service = models.OneToOneField(
        "municipal_services.MunicipalService",
        on_delete=models.PROTECT,
        related_name="asset_code_sequence",
    )
    last_number = models.PositiveBigIntegerField(default=0)

    class Meta:
        verbose_name = "تسلسل رموز الأصول"
        verbose_name_plural = "تسلسلات رموز الأصول"

    def __str__(self):
        return f"{self.service.name_ar}: {self.last_number}"


class MunicipalAsset(models.Model):
    class Status(models.TextChoices):
        UNKNOWN = "unknown", "غير محدد"
        OPERATIONAL = "operational", "يعمل"
        NEEDS_MAINTENANCE = (
            "needs_maintenance",
            "يحتاج إلى صيانة",
        )
        UNDER_MAINTENANCE = (
            "under_maintenance",
            "تحت الصيانة",
        )
        OUT_OF_SERVICE = (
            "out_of_service",
            "خارج الخدمة",
        )

    class Condition(models.TextChoices):
        UNKNOWN = "unknown", "غير محددة"
        GOOD = "good", "جيدة"
        FAIR = "fair", "مقبولة"
        POOR = "poor", "سيئة"
        CRITICAL = "critical", "حرجة"

    asset_code = models.CharField(
        max_length=50,
        unique=True,
        verbose_name="رمز الأصل",
    )
    asset_type = models.ForeignKey(
        AssetType,
        on_delete=models.PROTECT,
        related_name="assets",
        verbose_name="نوع الأصل",
    )
    name_ar = models.CharField(
        max_length=150,
        blank=True,
        verbose_name="اسم الأصل",
    )
    name_en = models.CharField(
        max_length=150,
        blank=True,
        verbose_name="الاسم بالإنجليزية",
    )
    neighborhood = models.ForeignKey(
        "locations.Neighborhood",
        on_delete=models.PROTECT,
        related_name="assets",
        null=True,
        blank=True,
        verbose_name="الحي",
    )
    address = models.CharField(
        max_length=255,
        blank=True,
        verbose_name="العنوان",
    )
    location_reference = models.OneToOneField(
        "locations.LocationReference",
        on_delete=models.PROTECT,
        related_name="municipal_asset",
        null=True,
        blank=True,
        verbose_name="المرجع المكاني",
    )
    location = models.PointField(
        srid=4326,
        verbose_name="الموقع",
    )
    status = models.CharField(
        max_length=30,
        choices=Status.choices,
        default=Status.UNKNOWN,
    )
    condition = models.CharField(
        max_length=20,
        choices=Condition.choices,
        default=Condition.UNKNOWN,
    )
    installation_date = models.DateField(
        null=True,
        blank=True,
        verbose_name="تاريخ التركيب",
    )
    last_maintenance_date = models.DateField(
        null=True,
        blank=True,
        verbose_name="تاريخ آخر صيانة",
    )
    notes = models.TextField(
        blank=True,
        verbose_name="ملاحظات",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["asset_code"]

    def __str__(self):
        return (
            f"{self.asset_code} - "
            f"{self.asset_type.service.name_ar}"
        )

    def save(self, *args, **kwargs):
        if self.asset_code:
            return super().save(*args, **kwargs)

        if self.asset_type_id is None:
            raise ValueError(
                "يجب تحديد نوع الأصل قبل إنشاء رمز الأصل."
            )

        service = self.asset_type.service
        prefix = ASSET_CODE_PREFIXES.get(
            service.name_ar,
            f"SVC{service.pk}",
        )

        with transaction.atomic():
            service.__class__.objects.select_for_update().get(
                pk=service.pk
            )

            sequence, created = (
                AssetCodeSequence.objects.get_or_create(
                    service=service,
                )
            )

            if created:
                sequence.last_number = (
                    self._largest_existing_code_number(
                        service.pk,
                        prefix,
                    )
                )

            sequence.last_number += 1
            sequence.save(update_fields=["last_number"])
            self.asset_code = (
                f"{prefix}-{sequence.last_number:04d}"
            )

            return super().save(*args, **kwargs)

    @classmethod
    def _largest_existing_code_number(
        cls,
        service_id,
        prefix,
    ):
        pattern = re.compile(
            rf"^{re.escape(prefix)}-(\d+)$",
            re.IGNORECASE,
        )
        largest_number = 0
        existing_codes = (
            cls.objects
            .filter(
                asset_type__service_id=service_id,
                asset_code__istartswith=f"{prefix}-",
            )
            .values_list("asset_code", flat=True)
        )

        for code in existing_codes:
            match = pattern.fullmatch(code.strip())

            if match:
                largest_number = max(
                    largest_number,
                    int(match.group(1)),
                )

        return largest_number

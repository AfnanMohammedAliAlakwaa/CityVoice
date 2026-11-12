from django.contrib.gis.db import models


class District(models.Model):
    name_ar = models.CharField(max_length=100, unique=True)
    name_en = models.CharField(max_length=100, blank=True)
    boundary = models.MultiPolygonField(
        srid=4326,
        null=True,
        blank=True,
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name_ar"]

    def __str__(self):
        return self.name_ar


class Neighborhood(models.Model):
    class BoundarySource(models.TextChoices):
        UNKNOWN = "unknown", "غير محدد"
        OFFICIAL = "official", "رسمي"
        GENERATED = "generated", "مولد تقريبيًا"

    district = models.ForeignKey(
        District,
        on_delete=models.PROTECT,
        related_name="neighborhoods",
    )
    name_ar = models.CharField(max_length=100)
    name_en = models.CharField(max_length=100, blank=True)
    center = models.PointField(
        srid=4326,
        null=True,
        blank=True,
        verbose_name="مركز الحي",
    )
    boundary = models.MultiPolygonField(
        srid=4326,
        null=True,
        blank=True,
    )
    boundary_source = models.CharField(
        max_length=20,
        choices=BoundarySource.choices,
        default=BoundarySource.UNKNOWN,
        verbose_name="مصدر الحدود",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["district", "name_ar"]
        constraints = [
            models.UniqueConstraint(
                fields=["district", "name_ar"],
                name="unique_neighborhood_per_district",
            )
        ]

    def __str__(self):
        return f"{self.name_ar} - {self.district.name_ar}"


class LocationReference(models.Model):
    class ReferenceType(models.TextChoices):
        ROAD = "road", "شارع أو طريق"
        LANDMARK = "landmark", "معلم قريب"

    class SourceLayer(models.TextChoices):
        ROADS = "roads", "طبقة الطرق"
        PLACES = "places", "طبقة الأماكن"

    source_layer = models.CharField(
        max_length=20,
        choices=SourceLayer.choices,
    )
    source_id = models.CharField(max_length=100)
    reference_type = models.CharField(
        max_length=20,
        choices=ReferenceType.choices,
    )
    name_ar = models.CharField(
        max_length=150,
        verbose_name="اسم المرجع المكاني",
    )
    source_class = models.CharField(
        max_length=50,
        blank=True,
        verbose_name="تصنيف المصدر",
    )
    geometry = models.GeometryField(
        srid=4326,
        verbose_name="الهندسة المكانية",
    )
    neighborhoods = models.ManyToManyField(
        Neighborhood,
        related_name="location_references",
        blank=True,
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["reference_type", "name_ar"]
        constraints = [
            models.UniqueConstraint(
                fields=["source_layer", "source_id"],
                name="unique_location_reference_source",
            )
        ]
        indexes = [
            models.Index(
                fields=["reference_type", "name_ar"],
                name="location_ref_type_name_idx",
            ),
        ]

    def __str__(self):
        return f"{self.name_ar} - {self.get_reference_type_display()}"

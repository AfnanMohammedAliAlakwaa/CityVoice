from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models.deletion import ProtectedError

from assets.models import (
    ASSET_CODE_PREFIXES,
    AssetCodeSequence,
    AssetType,
    MunicipalAsset,
)
from locations.models import LocationReference
from municipal_services.models import MunicipalService


ROAD_SERVICE_NAME = "الطرق والأرصفة"
ROAD_ASSET_TYPE_NAME = "طريق/شارع"
UNNAMED_ROAD_NAME = "طريق غير مسمى"
DEMO_ROAD_ASSET_TYPES = {
    "إشارة مرورية",
    "عيب طريق",
}


class Command(BaseCommand):
    help = (
        "Create or update municipal road assets from the imported "
        "LocationReference road geometries."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--replace-demo-assets",
            action="store_true",
            help=(
                "Remove imported demo traffic-signal and road-defect "
                "assets before creating the real named-road assets."
            ),
        )
        parser.add_argument(
            "--include-unnamed",
            action="store_true",
            help=(
                "Also create assets for roads whose source data has "
                "no name. By default only named roads become assets."
            ),
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show and validate changes without saving them.",
        )

    def handle(self, *args, **options):
        try:
            service = MunicipalService.objects.get(
                name_ar=ROAD_SERVICE_NAME,
            )
        except MunicipalService.DoesNotExist as exc:
            raise CommandError(
                f"Service '{ROAD_SERVICE_NAME}' was not found."
            ) from exc

        with transaction.atomic():
            road_type, _ = AssetType.objects.update_or_create(
                service=service,
                name_ar=ROAD_ASSET_TYPE_NAME,
                defaults={
                    "name_en": "Road / Street",
                    "is_active": True,
                },
            )

            deleted_count = 0

            if options["replace_demo_assets"]:
                demo_assets = MunicipalAsset.objects.filter(
                    asset_type__service=service,
                    asset_type__name_ar__in=(
                        DEMO_ROAD_ASSET_TYPES
                    ),
                    location_reference__isnull=True,
                )
                deleted_count = demo_assets.count()

                try:
                    demo_assets.delete()
                except ProtectedError as exc:
                    raise CommandError(
                        "Some demo road assets are linked to complaints "
                        "or work orders and cannot be removed."
                    ) from exc

                prefix = ASSET_CODE_PREFIXES.get(
                    service.name_ar,
                    f"SVC{service.pk}",
                )
                current_largest = (
                    MunicipalAsset._largest_existing_code_number(
                        service.pk,
                        prefix,
                    )
                )
                AssetCodeSequence.objects.update_or_create(
                    service=service,
                    defaults={"last_number": current_largest},
                )

            references = LocationReference.objects.filter(
                reference_type=(
                    LocationReference.ReferenceType.ROAD
                ),
                is_active=True,
                geometry__isnull=False,
            ).prefetch_related("neighborhoods")

            if not options["include_unnamed"]:
                references = references.exclude(
                    name_ar=UNNAMED_ROAD_NAME,
                )

            created_count = 0
            updated_count = 0
            skipped_count = 0

            for reference in references.iterator(chunk_size=200):
                geometry = reference.geometry

                if geometry is None:
                    skipped_count += 1
                    continue

                if geometry.srid != 4326:
                    geometry = geometry.clone()
                    geometry.transform(4326)

                if geometry.geom_type not in {
                    "LineString",
                    "MultiLineString",
                }:
                    skipped_count += 1
                    continue

                neighborhood = (
                    reference.neighborhoods
                    .order_by("name_ar")
                    .first()
                )
                neighborhood_names = list(
                    reference.neighborhoods
                    .order_by("name_ar")
                    .values_list("name_ar", flat=True)
                )
                address = "، ".join(neighborhood_names)

                asset, created = (
                    MunicipalAsset.objects.get_or_create(
                        location_reference=reference,
                        defaults={
                            "asset_code": "",
                            "asset_type": road_type,
                            "name_ar": reference.name_ar,
                            "name_en": "",
                            "neighborhood": neighborhood,
                            "address": address[:255],
                            "location": geometry.centroid,
                            "status": (
                                MunicipalAsset.Status.UNKNOWN
                            ),
                            "condition": (
                                MunicipalAsset.Condition.UNKNOWN
                            ),
                            "notes": (
                                "تم إنشاؤه آليًا من طبقة الطرق "
                                "المكانية."
                            ),
                        },
                    )
                )

                if created:
                    created_count += 1
                    continue

                asset.asset_type = road_type
                asset.name_ar = reference.name_ar
                asset.neighborhood = neighborhood
                asset.address = address[:255]
                asset.location = geometry.centroid
                asset.save(
                    update_fields=[
                        "asset_type",
                        "name_ar",
                        "neighborhood",
                        "address",
                        "location",
                        "updated_at",
                    ]
                )
                updated_count += 1

            if options["dry_run"]:
                transaction.set_rollback(True)

        self.stdout.write(
            self.style.SUCCESS(
                "Road assets: "
                f"created={created_count}, "
                f"updated={updated_count}, "
                f"deleted_demo={deleted_count}, "
                f"skipped={skipped_count}."
            )
        )

        if options["dry_run"]:
            self.stdout.write(
                self.style.WARNING(
                    "Dry run completed; no database changes were saved."
                )
            )

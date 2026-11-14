from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from django.contrib.gis.gdal import DataSource
from django.contrib.gis.geos import MultiPolygon
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from locations.models import (
    District,
    LocationReference,
    Neighborhood,
)


DISTRICT_LAYER_NAME = "main_dist.shp"
NEIGHBORHOOD_LAYER_NAME = "main_dist_serv.shp"
ROAD_LAYER_NAME = "main_dist_roads.shp"
PLACE_LAYER_NAME = "main_dist_pos.shp"

DEFAULT_NEIGHBORHOOD_CLASSES = {"suburb"}
OPTIONAL_SETTLEMENT_CLASSES = {"hamlet", "locality"}
PROJECTED_SRID = 32638


class Command(BaseCommand):
    help = (
        "Import Ma'in district, neighborhood centers, generated "
        "neighborhood polygons, roads, and landmarks from the QGIS ZIP. "
        "The command is safe to run more than once."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "zip_file",
            type=Path,
            help="Path to maen_dist_data ZIP file.",
        )
        parser.add_argument(
            "--include-settlements",
            action="store_true",
            help=(
                "Also import hamlet and locality records. By default only "
                "records classified as suburb are imported as neighborhoods."
            ),
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Validate and display the result without saving changes.",
        )

    def handle(self, *args, **options):
        zip_path = options["zip_file"].expanduser().resolve()

        if not zip_path.is_file():
            raise CommandError(f"ZIP file was not found: {zip_path}")

        allowed_classes = set(DEFAULT_NEIGHBORHOOD_CLASSES)
        if options["include_settlements"]:
            allowed_classes.update(OPTIONAL_SETTLEMENT_CLASSES)

        try:
            with TemporaryDirectory(prefix="maen_locations_") as temp_dir:
                self._extract_zip_safely(zip_path, Path(temp_dir))
                data_dir = Path(temp_dir)

                district_path = self._find_layer(
                    data_dir,
                    DISTRICT_LAYER_NAME,
                )
                neighborhoods_path = self._find_layer(
                    data_dir,
                    NEIGHBORHOOD_LAYER_NAME,
                )
                roads_path = self._find_layer(
                    data_dir,
                    ROAD_LAYER_NAME,
                )
                places_path = self._find_layer(
                    data_dir,
                    PLACE_LAYER_NAME,
                )

                with transaction.atomic():
                    district, district_created = self._import_district(
                        district_path
                    )
                    neighborhood_result = self._import_neighborhoods(
                        neighborhoods_path,
                        district,
                        allowed_classes,
                    )
                    generated_boundaries = self._generate_boundaries(
                        district
                    )
                    road_result = self._import_references(
                        roads_path,
                        district,
                        source_layer=(
                            LocationReference.SourceLayer.ROADS
                        ),
                        reference_type=(
                            LocationReference.ReferenceType.ROAD
                        ),
                    )
                    place_result = self._import_references(
                        places_path,
                        district,
                        source_layer=(
                            LocationReference.SourceLayer.PLACES
                        ),
                        reference_type=(
                            LocationReference.ReferenceType.LANDMARK
                        ),
                    )

                    if options["dry_run"]:
                        transaction.set_rollback(True)

        except BadZipFile as exc:
            raise CommandError(
                "The selected file is not a valid ZIP file."
            ) from exc

        action = "created" if district_created else "updated"
        self.stdout.write(
            self.style.SUCCESS(
                f"District '{district.name_ar}' was {action}."
            )
        )
        self.stdout.write(
            self.style.SUCCESS(
                "Neighborhoods: "
                f"created={neighborhood_result['created']}, "
                f"updated={neighborhood_result['updated']}, "
                f"skipped={neighborhood_result['skipped']}."
            )
        )
        self.stdout.write(
            self.style.SUCCESS(
                "Generated approximate neighborhood boundaries: "
                f"{generated_boundaries}."
            )
        )
        self._write_reference_result("Road references", road_result)
        self._write_reference_result("Landmark references", place_result)

        if options["dry_run"]:
            self.stdout.write(
                self.style.WARNING(
                    "Dry run completed; no database changes were saved."
                )
            )

    def _extract_zip_safely(self, zip_path, destination):
        with ZipFile(zip_path) as archive:
            destination_resolved = destination.resolve()

            for member in archive.infolist():
                member_path = (destination / member.filename).resolve()

                try:
                    member_path.relative_to(destination_resolved)
                except ValueError as exc:
                    raise CommandError(
                        "The ZIP file contains an unsafe path."
                    ) from exc

            archive.extractall(destination)

    def _find_layer(self, data_dir, filename):
        matches = [
            path
            for path in data_dir.rglob("*")
            if path.is_file() and path.name.lower() == filename.lower()
        ]

        if not matches:
            raise CommandError(
                f"Required layer '{filename}' was not found in the ZIP file."
            )

        return matches[0]

    def _import_district(self, layer_path):
        layer = DataSource(str(layer_path))[0]

        if len(layer) != 1:
            raise CommandError(
                "The district layer must contain exactly one feature."
            )

        feature = layer[0]
        name_ar = self._field_text(feature, "ADM2_AR") or "معين"
        name_en = self._field_text(feature, "ADM2_EN") or "Ma'in"
        geometry = feature.geom.geos.clone()

        if geometry.geom_type == "Polygon":
            geometry = MultiPolygon(geometry, srid=4326)
        elif geometry.geom_type != "MultiPolygon":
            raise CommandError(
                "The district geometry must be Polygon or MultiPolygon."
            )

        geometry.srid = 4326

        return District.objects.update_or_create(
            name_ar=name_ar,
            defaults={
                "name_en": name_en,
                "boundary": geometry,
                "is_active": True,
            },
        )

    def _import_neighborhoods(
        self,
        layer_path,
        district,
        allowed_classes,
    ):
        layer = DataSource(str(layer_path))[0]
        created_count = 0
        updated_count = 0
        skipped_count = 0
        seen_names = set()

        for feature in layer:
            name_ar = self._field_text(feature, "name")
            feature_class = self._field_text(
                feature,
                "fclass",
            ).lower()
            center = feature.geom.geos.clone()

            if (
                not name_ar
                or feature_class not in allowed_classes
                or name_ar in seen_names
                or center.geom_type != "Point"
            ):
                skipped_count += 1
                continue

            seen_names.add(name_ar)
            center.srid = 4326

            _, created = Neighborhood.objects.update_or_create(
                district=district,
                name_ar=name_ar,
                defaults={
                    "name_en": "",
                    "center": center,
                    "is_active": True,
                },
            )

            if created:
                created_count += 1
            else:
                updated_count += 1

        return {
            "created": created_count,
            "updated": updated_count,
            "skipped": skipped_count,
        }

    def _generate_boundaries(self, district):
        if district.boundary is None:
            raise CommandError(
                "A district boundary is required before generating "
                "neighborhood boundaries."
            )

        center_count = Neighborhood.objects.filter(
            district=district,
            is_active=True,
            center__isnull=False,
        ).count()

        if center_count < 2:
            raise CommandError(
                "At least two neighborhood centers are required to "
                "generate Voronoi boundaries."
            )

        neighborhood_table = connection.ops.quote_name(
            Neighborhood._meta.db_table
        )
        district_table = connection.ops.quote_name(
            District._meta.db_table
        )

        sql = f"""
            WITH district_geometry AS (
                SELECT
                    ST_Transform(boundary, %s) AS geom
                FROM {district_table}
                WHERE id = %s
            ),
            centers AS (
                SELECT
                    id,
                    ST_Transform(center, %s) AS geom
                FROM {neighborhood_table}
                WHERE district_id = %s
                  AND is_active = TRUE
                  AND center IS NOT NULL
            ),
            cells AS (
                SELECT
                    (ST_Dump(
                        ST_VoronoiPolygons(
                            ST_Collect(geom),
                            0.0,
                            (SELECT geom FROM district_geometry)
                        )
                    )).geom AS geom
                FROM centers
            ),
            assigned_cells AS (
                SELECT DISTINCT ON (centers.id)
                    centers.id,
                    ST_Multi(
                        ST_CollectionExtract(
                            ST_Intersection(
                                cells.geom,
                                district_geometry.geom
                            ),
                            3
                        )
                    ) AS geom
                FROM centers
                JOIN cells
                  ON ST_Intersects(cells.geom, centers.geom)
                CROSS JOIN district_geometry
                WHERE NOT ST_IsEmpty(
                    ST_Intersection(
                        cells.geom,
                        district_geometry.geom
                    )
                )
                ORDER BY
                    centers.id,
                    ST_Area(
                        ST_Intersection(
                            cells.geom,
                            district_geometry.geom
                        )
                    ) DESC
            )
            UPDATE {neighborhood_table} AS neighborhood
            SET
                boundary = ST_Transform(
                    assigned_cells.geom,
                    4326
                ),
                boundary_source = %s,
                updated_at = CURRENT_TIMESTAMP
            FROM assigned_cells
            WHERE neighborhood.id = assigned_cells.id
        """

        with connection.cursor() as cursor:
            cursor.execute(
                sql,
                [
                    PROJECTED_SRID,
                    district.pk,
                    PROJECTED_SRID,
                    district.pk,
                    Neighborhood.BoundarySource.GENERATED,
                ],
            )

        return Neighborhood.objects.filter(
            district=district,
            boundary_source=(
                Neighborhood.BoundarySource.GENERATED
            ),
            boundary__isnull=False,
        ).count()

    def _import_references(
        self,
        layer_path,
        district,
        source_layer,
        reference_type,
    ):
        layer = DataSource(str(layer_path))[0]
        created_count = 0
        updated_count = 0
        skipped_count = 0
        linked_count = 0
        seen_source_ids = set()

        for feature in layer:
            name_ar = self._field_text(feature, "name")

            if feature.geom is None:
                skipped_count += 1
                continue

            if not name_ar:
                if (
                    reference_type
                    == LocationReference.ReferenceType.ROAD
                ):
                    name_ar = "طريق غير مسمى"
                else:
                    skipped_count += 1
                    continue

            osm_id = self._field_text(feature, "osm_id")
            source_id = osm_id or f"feature:{feature.fid}"
            seen_source_ids.add(source_id)

            geometry = feature.geom.geos.clone()
            geometry.srid = 4326

            reference, created = (
                LocationReference.objects.update_or_create(
                    source_layer=source_layer,
                    source_id=source_id,
                    defaults={
                        "reference_type": reference_type,
                        "name_ar": name_ar,
                        "source_class": self._field_text(
                            feature,
                            "fclass",
                        ),
                        "geometry": geometry,
                        "is_active": True,
                    },
                )
            )

            neighborhood_ids = list(
                Neighborhood.objects.filter(
                    district=district,
                    is_active=True,
                    boundary__intersects=geometry,
                ).values_list("pk", flat=True)
            )
            reference.neighborhoods.set(neighborhood_ids)

            if neighborhood_ids:
                linked_count += 1

            if created:
                created_count += 1
            else:
                updated_count += 1

        deactivated_count = (
            LocationReference.objects
            .filter(source_layer=source_layer)
            .exclude(source_id__in=seen_source_ids)
            .update(is_active=False)
        )

        return {
            "created": created_count,
            "updated": updated_count,
            "linked": linked_count,
            "deactivated": deactivated_count,
            "skipped": skipped_count,
        }

    def _write_reference_result(self, label, result):
        self.stdout.write(
            self.style.SUCCESS(
                f"{label}: "
                f"created={result['created']}, "
                f"updated={result['updated']}, "
                f"linked={result['linked']}, "
                f"deactivated={result['deactivated']}, "
                f"skipped={result['skipped']}."
            )
        )

    @staticmethod
    def _field_text(feature, field_name):
        try:
            value = feature[field_name].value
        except (KeyError, TypeError):
            return ""

        if value is None:
            return ""

        return str(value).strip()

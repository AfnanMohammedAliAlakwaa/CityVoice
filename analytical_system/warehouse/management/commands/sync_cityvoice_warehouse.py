import json
import sys
from django.core.management.base import BaseCommand, CommandError
from django.db import connections
from django.db.migrations.executor import MigrationExecutor
from warehouse.etl.source import configure_source, source_snapshot, warehouse_lock, SOURCE_ALIAS
from warehouse.etl.load import Publisher
from warehouse.etl.report import validate_snapshot, publication_report, write_report


class Command(BaseCommand):
    help = "Read a consistent operational snapshot and upsert the CityVoice warehouse."

    def add_arguments(self, parser):
        parser.add_argument("--source-config-stdin", action="store_true")
        parser.add_argument("--check-only", action="store_true")
        parser.add_argument("--validate-only", action="store_true")
        parser.add_argument("--report")
        parser.add_argument("--scope-district-id", type=int)

    def handle(self, *args, **options):
        if not options["source_config_stdin"] or sys.stdin.isatty():
            raise CommandError("Use run_cityvoice_etl.py from the CityVoice repository root.")
        try:
            config = json.load(sys.stdin)
        except (ValueError, TypeError):
            raise CommandError("Invalid source connection settings input.") from None
        try:
            alias = configure_source(config)
            with warehouse_lock():
                executor = MigrationExecutor(connections["default"])
                if executor.migration_plan(executor.loader.graph.leaf_nodes("warehouse")):
                    raise CommandError("Apply pending warehouse migrations before running ETL.")
                with source_snapshot(alias) as (data, cutoff):
                    pass  # Snapshot is fully materialized; release the source transaction promptly.
                self.stdout.write(json.dumps({
                    "source_database": str(config["NAME"]),
                    "warehouse_database": str(connections["default"].settings_dict["NAME"]),
                    "snapshot_at": cutoff.isoformat(),
                    "source_rows": {name: len(rows) for name, rows in data.items()},
                }, ensure_ascii=False))
                if options["check_only"]:
                    self.stdout.write(self.style.SUCCESS("Connection/schema check succeeded; no warehouse data changed."))
                    return
                if options["validate_only"]:
                    report=validate_snapshot(data,cutoff,options["scope_district_id"])
                    self.stdout.write(json.dumps(report["data_quality"],ensure_ascii=False))
                    if options["report"]:
                        write_report(report,options["report"])
                        self.stdout.write("Quality JSON/HTML reports saved; no warehouse data changed.")
                    return
                run = Publisher(data, cutoff,scope_district_id=options["scope_district_id"]).publish()
                if options["report"]:
                    try:
                        write_report(publication_report(run),options["report"])
                        self.stdout.write("Quality JSON/HTML reports saved.")
                    except (OSError,ValueError):
                        self.stdout.write(self.style.WARNING("ETL publication succeeded, but local report export failed. Audit remains in warehouse."))
                self.stdout.write(json.dumps({
                    "etl_run": run.pk, "status": run.status,
                    "loaded": run.watermarks_after["loaded_counts"], "rejected_rows": run.rows_rejected,
                    "quality":run.watermarks_after["data_quality"]["issues_by_severity"],
                }, ensure_ascii=False))
                if run.rows_rejected:
                    self.stdout.write(self.style.WARNING("Completed with rejected rows. Review warehouse ETLRejectedRecord before using report totals."))
                elif run.quality_issues.filter(severity="warning").exists():
                    self.stdout.write(self.style.WARNING("ETL published with quality warnings. Review quality issues before final analysis."))
                else:
                    self.stdout.write(self.style.SUCCESS("ETL completed successfully."))
        except CommandError:
            raise
        except ValueError as error:
            # ValueErrors here have explicit configuration messages, never connection strings.
            raise CommandError(str(error)) from None
        except Exception as error:
            detail = str(error)
            for secret in (config.get("PASSWORD"), connections["default"].settings_dict.get("PASSWORD")):
                if secret:
                    detail = detail.replace(str(secret), "***")
            raise CommandError(
                f"ETL failed ({type(error).__name__}). Check database access and source schema. "
                "A failed publication retains the previous successful snapshot. " + detail[:1000]
            ) from None
        finally:
            if SOURCE_ALIAS in connections:
                connections[SOURCE_ALIAS].close()

from django.core.management.base import BaseCommand, CommandError
from warehouse.models import ETLRun
from warehouse.etl.report import publication_report, write_report


class Command(BaseCommand):
    help="Export a stored ETL quality audit to sanitized JSON and HTML, without reloading source data."

    def add_arguments(self,parser):
        parser.add_argument("--run-id",type=int)
        parser.add_argument("--report",default="etl_reports/latest_quality.json")

    def handle(self,*args,**options):
        rows=ETLRun.objects.filter(status=ETLRun.Status.SUCCEEDED)
        if options["run_id"] is not None: rows=rows.filter(pk=options["run_id"])
        run=rows.order_by("-pk").first()
        if run is None: raise CommandError("No matching successful ETL run found.")
        try: path=write_report(publication_report(run),options["report"])
        except (ValueError,OSError) as error: raise CommandError(str(error)) from None
        self.stdout.write(self.style.SUCCESS(f"Quality audit for ETL run {run.pk}: {path} and {path.with_suffix('.html')}"))

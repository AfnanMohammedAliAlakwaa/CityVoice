import json
import os
import sys
import uuid
from django.core.management.base import BaseCommand, CommandError
from django.db import connections
from django.db.migrations.executor import MigrationExecutor
from warehouse import models as m
from warehouse.etl.source import configure_source,warehouse_lock,SOURCE_ALIAS
from warehouse.etl.incremental_source import incremental_snapshot,acknowledge_events,source_identity
from warehouse.etl.incremental_plan import PublicationPlan
from warehouse.etl.load import Publisher
from warehouse.etl.report import validate_snapshot,publication_report,write_report

class Command(BaseCommand):
    help = 'Load a full initial baseline once, then committed source changes and their affected dependencies.'

    def add_arguments(self,parser):
        parser.add_argument('--source-config-stdin',action='store_true')
        parser.add_argument('--check-only',action='store_true')
        parser.add_argument('--validate-only',action='store_true')
        parser.add_argument('--full-refresh',action='store_true')
        parser.add_argument('--report')
        parser.add_argument('--scope-district-id',type=int)

    def handle(self,*args,**options):
        if not options['source_config_stdin'] or sys.stdin.isatty():
            raise CommandError('Use run_cityvoice_etl.py from the project root.')
        try:config=json.load(sys.stdin)
        except (ValueError,TypeError):raise CommandError('Invalid source settings input.') from None
        if not isinstance(config,dict):raise CommandError('Invalid source settings input.')
        web_job_id=os.environ.get('CITYVOICE_ETL_WEB_JOB_ID')
        if web_job_id:
            try:web_job_id=str(uuid.UUID(web_job_id))
            except ValueError:raise CommandError('Invalid ETL job correlation.') from None
        try:
            alias=configure_source(config)
            with warehouse_lock():
                executor=MigrationExecutor(connections['default'])
                if executor.migration_plan(executor.loader.graph.leaf_nodes('warehouse')):
                    raise CommandError('Apply pending warehouse migrations before ETL.')
                state=m.ETLIncrementalState.objects.filter(pipeline_name='cityvoice_to_dw').first()
                scope=options['scope_district_id']
                if scope is None and state is not None:scope=state.scope_district_id
                identity=source_identity(config)
                force=options['full_refresh']
                if state and not force:
                    if identity!=state.source_identity:raise CommandError('Source database identity changed. Review settings, then use --full-refresh for a new baseline.')
                    if scope!=state.scope_district_id:raise CommandError('Geographic scope changed. Use --full-refresh to revalidate all facts.')
                consumer=uuid.uuid4() if force or state is None else state.consumer_id
                with incremental_snapshot(consumer,initialized=bool(state),force_full=force,alias=alias) as snapshot:
                    data,cutoff,epoch,events,affected,full=snapshot
                    if state and not force and str(state.tracker_epoch)!=epoch:
                        raise CommandError('Source tracking epoch changed. Use --full-refresh after reviewing the restored/source database.')
                self.stdout.write(json.dumps({'mode':'full_initial_or_refresh' if full else 'incremental_cdc',
                    'source_event_count':len(events),'source_rows':{e:len(rows) for e,rows in data.items()},
                    'affected_complaints':len(affected['complaints']),'snapshot_at':cutoff.isoformat()},ensure_ascii=False))
                if options['check_only']:
                    self.stdout.write(self.style.SUCCESS('Source tracking and destination schema checked; no data or checkpoints changed.'))
                    return
                if options['validate_only']:
                    report=validate_snapshot(data,cutoff,scope)
                    report.update(extraction_mode='full' if full else 'incremental_cdc',source_event_count=len(events))
                    if options['report']:write_report(report,options['report'])
                    self.stdout.write(json.dumps(report['data_quality'],ensure_ascii=False))
                    self.stdout.write('Validation only; no source acknowledgements or destination checkpoints changed.')
                    return
                def checkpoint(run):
                    # Called inside the same destination transaction as all facts,
                    # dimensions and quality audit rows. Failure rolls it all back.
                    if web_job_id:
                        run.watermarks_after['web_job_id']=web_job_id
                        run.save(update_fields=['watermarks_after'])
                    m.ETLIncrementalState.objects.update_or_create(pipeline_name='cityvoice_to_dw',defaults={
                        'consumer_id':consumer,'source_identity':identity,'tracker_epoch':epoch,
                        'scope_district_id':scope,'last_successful_run':run,'last_successful_cutoff':cutoff})
                plan=PublicationPlan(affected,full=full,event_ids=[e['id'] for e in events],
                    previous_run_id=state.last_successful_run_id if state else None,checkpoint=checkpoint)
                plan.web_job_id=web_job_id
                run=Publisher(data,cutoff,scope_district_id=scope,plan=plan).publish()
                # At-least-once delivery: an acknowledgement error leaves events
                # pending, so the next successful run can replay them safely.
                try:
                    acknowledge_events(config,consumer,[e['id'] for e in events],epoch)
                    run.watermarks_after['source_ack_status']='complete'
                except Exception:
                    run.watermarks_after['source_ack_status']='pending_replay'
                    self.stdout.write(self.style.WARNING('Warehouse commit succeeded; source acknowledgement failed. Pending events will be replayed safely on the next run.'))
                run.save(update_fields=['watermarks_after'])
                if options['report']:
                    try:write_report(publication_report(run),options['report'])
                    except (OSError,ValueError):self.stdout.write(self.style.WARNING('ETL succeeded; local report export failed. Audit remains in the warehouse.'))
                self.stdout.write(json.dumps({'etl_run':run.pk,'status':run.status,'mode':run.watermarks_after['mode'],
                    'loaded':run.watermarks_after['loaded_counts'],'warehouse_current':run.watermarks_after['warehouse_current_counts'],
                    'rejected_rows':run.rows_rejected,'source_ack_status':run.watermarks_after['source_ack_status']},ensure_ascii=False))
                if run.rows_rejected or run.quality_issues.filter(severity='warning').exists():
                    self.stdout.write(self.style.WARNING('ETL committed with quality issues; review the current run. Rejected source changes are quarantined until corrected and changed again or a full refresh is requested.'))
                else:self.stdout.write(self.style.SUCCESS('ETL completed successfully.'))
        except CommandError:raise
        except ValueError as error:raise CommandError(str(error)) from None
        except Exception as error:
            raise CommandError('ETL failed ('+type(error).__name__+'). Apply migrations in both systems and check database access. The last committed checkpoint and previous successful warehouse state remain available; unacknowledged events are retained.') from None
        finally:
            if SOURCE_ALIAS in connections:connections[SOURCE_ALIAS].close()

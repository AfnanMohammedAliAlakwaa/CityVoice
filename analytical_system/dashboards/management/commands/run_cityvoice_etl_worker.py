from django.core.management.base import BaseCommand,CommandError
from dashboards.etl_worker import Worker

class Command(BaseCommand):
    help='Internal CityVoice ETL background worker. Started automatically by the analytical app.'
    def handle(self,*args,**kwargs):
        try:Worker().serve()
        except Exception as error:raise CommandError('ETL worker stopped ('+type(error).__name__+'). Existing committed data is preserved.') from None

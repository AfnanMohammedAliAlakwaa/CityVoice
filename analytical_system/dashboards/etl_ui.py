import uuid
from django.db import DatabaseError
from django.urls import reverse
from .etl_control import control_status
from .etl_control_models import ETLAutomationSettings

def control_context(user):
    try:
        data=control_status(user)
        data.update(request_id=str(uuid.uuid4()),intervals=[(5,'كل 5 دقائق'),(15,'كل 15 دقيقة'),(30,'كل 30 دقيقة'),(60,'كل ساعة')],
            status_url=reverse('analytical_auth:warehouse_etl_status'),run_url=reverse('analytical_auth:warehouse_etl_run'),schedule_url=reverse('analytical_auth:warehouse_etl_schedule'))
        return data
    except (DatabaseError,ETLAutomationSettings.DoesNotExist):return {'available':False}

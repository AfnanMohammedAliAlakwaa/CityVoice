from django.apps import AppConfig


class DashboardsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'dashboards'

    def ready(self):
        from . import access  # noqa: F401

        from .etl_startup import start_web_watchdog
        start_web_watchdog()

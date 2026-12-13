from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView
from django.conf import settings
from django.conf.urls.static import static

urlpatterns = [
    path(
        "admin/",
        admin.site.urls,
    ),
    path(
        "",
        RedirectView.as_view(
            pattern_name="analytical_auth:login",
            permanent=False,
        ),
    ),
    path(
        "",
        include("dashboards.lamp_urls"),
    ),
]
if settings.DEBUG:
    urlpatterns += static(
        settings.MEDIA_URL,
        document_root=settings.MEDIA_ROOT,
    )
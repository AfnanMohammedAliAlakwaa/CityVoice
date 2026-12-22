from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path, reverse_lazy
from django.contrib.auth.views import LogoutView


urlpatterns = [
    path("worker/chat/", include("worker_chat.urls")),
    path(
        "admin/logout/",
        admin.site.admin_view(
            LogoutView.as_view(
                next_page=reverse_lazy("admin:login"),
            )
        ),
    ),
    path(
        "admin/",
        admin.site.urls,
    ),
    path(
        "accounts/",
        include("accounts.urls"),
    ),
    path(
        "locations/",
        include("locations.urls"),
    ),
    path(
        "municipality/",
        include("municipal_portal.urls"),
    ),
    path(
        "feedback/",
        include("feedback.urls"),
    ),
    path(
        "worker/",
        include("field_worker_portal.urls"),
    ),
    path(
        "internal/management/",
        include("maintenance.management_urls"),
    ),
    path(
        "",
        include("citizen_portal.urls"),
    ),
]


if settings.DEBUG:
    urlpatterns += static(
        settings.MEDIA_URL,
        document_root=settings.MEDIA_ROOT,
    )
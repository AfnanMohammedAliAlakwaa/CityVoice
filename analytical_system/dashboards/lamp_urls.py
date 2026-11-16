from django.urls import path

from .lamp_auth import (
    AnalyticalLoginView,
    AnalyticalLogoutView,
    AnalyticalReadyView,
)


app_name = "analytical_auth"


urlpatterns = [
    path(
        "login/",
        AnalyticalLoginView.as_view(),
        name="login",
    ),
    path(
        "logout/",
        AnalyticalLogoutView.as_view(),
        name="logout",
    ),
    path(
        "ready/",
        AnalyticalReadyView.as_view(),
        name="ready",
    ),
]
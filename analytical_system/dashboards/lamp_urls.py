from django.urls import path

from . import account_views, staff_views, team_views, views
from .lamp_auth import (
    AnalyticalLoginView,
    AnalyticalLogoutView,
    AnalyticalReadyView,
)
from . import profile_views, etl_views


app_name = "analytical_auth"


urlpatterns = [
    path('warehouse/etl/status/',etl_views.status,name='warehouse_etl_status'),
    path('warehouse/etl/run/',etl_views.run,name='warehouse_etl_run'),
    path('warehouse/etl/schedule/',etl_views.schedule,name='warehouse_etl_schedule'),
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
    path(
        "dashboard/",
        views.overview,
        name="dashboard",
    ),
    path(
        "analysis/",
        views.analysis,
        name="analysis",
    ),
    path(
        "findings/",
        views.findings,
        name="findings",
    ),
    path(
        "warehouse/",
        views.warehouse,
        name="warehouse",
    ),
    path(
        "users/",
        account_views.users,
        name="users",
    ),
    path(
        "users/new/",
        account_views.account,
        name="user_create",
    ),
    path(
        "users/<int:pk>/",
        account_views.account,
        name="user_edit",
    ),
    path(
        "users/<int:pk>/permissions/",
        account_views.account,
        {"action": "permissions"},
        name="user_permissions",
    ),
    path(
        "users/<int:pk>/reset/",
        account_views.account,
        {"action": "reset"},
        name="user_reset",
    ),
    path(
        "teams/",
        team_views.teams,
        name="teams",
    ),
    path(
        "teams/new/",
        team_views.team_form,
        name="team_create",
    ),
    path(
        "teams/<int:pk>/",
        team_views.team_form,
        name="team_edit",
    ),
        path(
        "users/staff/new/",
        staff_views.staff_account,
        name="staff_create",
    ),
    path(
        "users/staff/<int:pk>/",
        staff_views.staff_account,
        name="staff_edit",
    ),
    path(
        "users/staff/<int:pk>/password/",
        staff_views.staff_account,
        {"action": "reset"},
        name="staff_reset",
    ),
        path(
        "profile/avatar/",
        profile_views.update_avatar,
        name="profile_avatar",
    ),
]
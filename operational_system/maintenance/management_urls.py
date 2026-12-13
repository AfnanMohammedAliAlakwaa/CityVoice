from django.urls import path

from accounts import management_api as account_management_api

from . import management_api


app_name = "maintenance_management"


urlpatterns = [
    path(
        "catalog/",
        management_api.management_catalog,
        name="catalog",
    ),
    path(
        "teams/",
        management_api.save_maintenance_team,
        name="team_create",
    ),
    path(
        "teams/<int:team_id>/",
        management_api.save_maintenance_team,
        name="team_update",
    ),
    path(
        "users/",
        account_management_api.list_operational_accounts,
        name="user_list",
    ),
    path(
        "users/new/",
        account_management_api.save_operational_account,
        name="user_create",
    ),
    path(
        "users/<int:user_id>/",
        account_management_api.save_operational_account,
        name="user_update",
    ),
    path(
        "users/<int:user_id>/password/",
        account_management_api.reset_operational_password,
        name="user_password",
    ),
        path(
        "auth/manager/",
        account_management_api.authenticate_management_manager,
        name="manager_authenticate",
    ),

    path("auth/manager/<int:user_id>/", account_management_api.management_manager_identity, name="manager_identity"),
]
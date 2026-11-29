from django.urls import path

from . import account_views, views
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
    path('dashboard/', views.overview, name='dashboard'),
    path('analysis/', views.analysis, name='analysis'),
    path('findings/', views.findings, name='findings'),
    path('warehouse/', views.warehouse, name='warehouse'),
    path('users/', account_views.users, name='users'),
    path('users/new/', account_views.account, name='user_create'),
    path('users/<int:pk>/', account_views.account, name='user_edit'),
    path('users/<int:pk>/permissions/', account_views.account,
         {'action': 'permissions'}, name='user_permissions'),
    path('users/<int:pk>/reset/', account_views.account,
         {'action': 'reset'}, name='user_reset'),
]

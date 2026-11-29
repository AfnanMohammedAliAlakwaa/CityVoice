from django import forms
from django.conf import settings
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.mixins import (
    LoginRequiredMixin,
    UserPassesTestMixin,
)
from django.contrib.auth.views import LoginView, LogoutView
from django.core.exceptions import ValidationError
from django.urls import reverse_lazy
from django.views.generic import TemplateView


from .access import SCOPES, can_access, can_sign_in


class AnalyticalAuthenticationForm(AuthenticationForm):
    remember_me = forms.BooleanField(
        required=False,
        label="تذكرني",
    )

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)

        if not can_sign_in(user):
            raise ValidationError(
                "هذا الحساب غير مخوّل بالدخول إلى النظام التحليلي.",
                code="analytics_access",
            )


class AnalyticalLoginView(LoginView):
    template_name = "dashboards/lamp_login.html"

    authentication_form = AnalyticalAuthenticationForm

    def get_default_redirect_url(self):
        for route, (scope, _) in zip(
            ("dashboard", "analysis", "findings", "warehouse"), SCOPES,
        ):
            if can_access(self.request.user, scope):
                return reverse_lazy(f"analytical_auth:{route}")
        return reverse_lazy("analytical_auth:login")

    def form_valid(self, form):
        response = super().form_valid(form)

        if form.cleaned_data["remember_me"]:
            self.request.session.set_expiry(
                settings.SESSION_COOKIE_AGE,
            )
        else:
            self.request.session.set_expiry(0)

        return response


class AnalyticalReadyView(
    LoginRequiredMixin,
    UserPassesTestMixin,
    TemplateView,
):
    template_name = "dashboards/analytics_ready.html"

    login_url = reverse_lazy("analytical_auth:login")

    def test_func(self):
        return can_sign_in(self.request.user)


class AnalyticalLogoutView(LogoutView):
    next_page = reverse_lazy("analytical_auth:login")
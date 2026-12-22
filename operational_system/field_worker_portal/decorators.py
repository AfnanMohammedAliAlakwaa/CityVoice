from functools import wraps

from django.shortcuts import redirect
from accounts.portal_access import deny_wrong_portal


def field_worker_required(view_func):
    @wraps(view_func)
    def wrapped_view(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect("field_worker_portal:login")

        if (
            not request.user.is_active
            or request.user.role != "field_worker"
            or request.user.is_superuser
        ):
            return deny_wrong_portal(request)

        return view_func(request, *args, **kwargs)

    return wrapped_view

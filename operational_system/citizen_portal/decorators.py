from functools import wraps

from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from accounts.portal_access import redirect_to_user_portal


def is_citizen_user(user):
    return (
        user.is_authenticated
        and user.is_active
        and user.role == "citizen"
        and not user.is_staff
        and not user.is_superuser
    )


def redirect_non_citizen(user):
    return redirect_to_user_portal(user)


def citizen_required(view):
    @wraps(view)
    @login_required(login_url="citizen_portal:auth")
    def wrapped(request, *args, **kwargs):
        if not is_citizen_user(request.user):
            if request.method in {"GET", "HEAD"}:
                return redirect_non_citizen(request.user)
            return HttpResponseForbidden("Access denied.")

        return view(request, *args, **kwargs)

    return wrapped

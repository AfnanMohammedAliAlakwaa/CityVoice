from django.http import HttpResponseForbidden
from django.shortcuts import redirect


def redirect_to_user_portal(user):
    if not user.is_authenticated:
        return redirect("citizen_portal:auth")

    if not user.is_active:
        return HttpResponseForbidden("Inactive account.")

    if user.is_superuser:
        return redirect("admin:index")

    if user.role == "field_worker":
        return redirect("field_worker_portal:dashboard")

    if user.role in {"municipal_employee", "municipal_manager"}:
        return redirect("municipal_portal:dashboard")

    if user.is_staff:
        return redirect("admin:index")

    if user.role == "citizen":
        return redirect("citizen_portal:home")

    return HttpResponseForbidden("Access denied.")


def deny_wrong_portal(request):
    if request.method in {"GET", "HEAD"}:
        return redirect_to_user_portal(request.user)

    return HttpResponseForbidden("Access denied.")

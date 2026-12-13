import re

from .operational_client import (
    OperationalConnectionError,
    management_request,
)


def _manager_from_response(data, expected_id=None):
    if data.get("authenticated") is False:
        return None

    manager = data.get("manager")
    valid = (
        data.get("authenticated") is True
        and isinstance(manager, dict)
        and type(manager.get("id")) is int
        and manager["id"] > 0
        and manager.get("role") == "municipal_manager"
        and manager.get("is_active") is True
        and isinstance(manager.get("session_stamp"), str)
        and re.fullmatch(r"[0-9a-f]{64}", manager["session_stamp"]) is not None
    )

    if valid:
        for name, limit in (
            ("username", 150), ("first_name", 150),
            ("last_name", 150), ("email", 254),
        ):
            value = manager.get(name)
            if not isinstance(value, str) or len(value) > limit:
                valid = False
                break

    if not valid or not manager["username"].strip():
        raise OperationalConnectionError("تعذر التحقق من بيانات حساب المدير.")

    if expected_id is not None and manager["id"] != expected_id:
        raise OperationalConnectionError("تعذر تأكيد هوية حساب المدير.")

    return manager


def authenticate_manager(username, password):
    return _manager_from_response(management_request(
        "auth/manager/",
        payload={"username": username, "password": password},
    ))


def get_manager_identity(manager_id):
    manager_id = int(manager_id)
    return _manager_from_response(
        management_request(f"auth/manager/{manager_id}/"),
        expected_id=manager_id,
    )

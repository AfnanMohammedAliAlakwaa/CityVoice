import json
import os

from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class OperationalConnectionError(Exception):
    pass


class OperationalValidationError(Exception):
    def __init__(self, message, errors=None):
        super().__init__(message)
        self.errors = errors if isinstance(errors, dict) else {}


def management_request(path, payload=None):
    key = os.getenv(
        "CITYVOICE_MANAGEMENT_KEY",
        "",
    ).strip()

    if not key:
        raise OperationalConnectionError(
            "مفتاح الربط غير متاح في النظام التحليلي."
        )

    base_url = os.getenv(
        "CITYVOICE_OPERATIONAL_URL",
        "http://127.0.0.1:8000",
    ).rstrip("/")

    headers = {
        "Accept": "application/json",
        "X-CityVoice-Management-Key": key,
    }

    body = None

    if payload is not None:
        body = json.dumps(
            payload,
            ensure_ascii=False,
        ).encode("utf-8")

        headers["Content-Type"] = "application/json"

    request = Request(
        url=f"{base_url}/internal/management/{path.lstrip('/')}",
        data=body,
        headers=headers,
        method="POST" if payload is not None else "GET",
    )

    try:
        with urlopen(request, timeout=10) as response:
            result = json.load(response)

    except HTTPError as exc:
        error_data = {}

        try:
            error_data = json.loads(
                exc.read().decode("utf-8")
            )
        except (ValueError, UnicodeError):
            pass
        finally:
            exc.close()

        if not isinstance(error_data, dict):
            error_data = {}

        if exc.code in (400, 409):
            raise OperationalValidationError(
                error_data.get(
                    "error",
                    "راجعي البيانات المدخلة.",
                ),
                error_data.get("errors"),
            ) from exc

        if exc.code in (401, 403):
            message = (
                "رفض النظام التشغيلي الاتصال. "
                "تحققي من مفتاح الربط وأعيدي تشغيل السيرفرين."
            )
        elif exc.code == 404:
            message = "السجل أو مسار الربط غير موجود."
        elif exc.code == 503:
            message = "خدمة الإدارة غير مهيأة في النظام التشغيلي."
        else:
            message = (
                "حدث خطأ في النظام التشغيلي "
                f"برمز HTTP {exc.code}."
            )

        raise OperationalConnectionError(message) from exc

    except (URLError, TimeoutError, OSError) as exc:
        if payload is not None:
            message = (
                "تعذر الحصول على نتيجة الحفظ. "
                "تحققي من قائمة الفرق قبل إعادة المحاولة."
            )
        else:
            message = (
                "تعذر الاتصال بالنظام التشغيلي. "
                "تأكدي أنه يعمل على المنفذ 8000."
            )

        raise OperationalConnectionError(message) from exc

    except (ValueError, UnicodeError) as exc:
        raise OperationalConnectionError(
            "أعاد النظام التشغيلي استجابة غير صالحة."
        ) from exc

    if not isinstance(result, dict):
        raise OperationalConnectionError(
            "صيغة استجابة النظام التشغيلي غير صحيحة."
        )

    return result


def get_management_catalog():
    data = management_request("catalog/")

    if any(
        not isinstance(data.get(key), list)
        for key in ("services", "workers", "teams")
    ):
        raise OperationalConnectionError(
            "استجابة النظام التشغيلي لا تحتوي على البيانات المطلوبة."
        )

    return data


def save_management_team(payload, team_id=None):
    path = (
        f"teams/{int(team_id)}/"
        if team_id is not None
        else "teams/"
    )

    result = management_request(
        path,
        payload=payload,
    )

    if not isinstance(result.get("team"), dict):
        raise OperationalConnectionError(
            "تعذر تأكيد نتيجة الحفظ. "
            "تحققي من قائمة الفرق قبل إعادة المحاولة."
        )

    return result["team"]

def get_management_accounts():
    data = management_request("users/")

    if not isinstance(data.get("users"), list):
        raise OperationalConnectionError(
            "استجابة النظام التشغيلي لا تحتوي على قائمة المستخدمين."
        )

    return data


def save_management_account(payload, user_id=None):
    path = (
        f"users/{int(user_id)}/"
        if user_id is not None
        else "users/new/"
    )

    result = management_request(
        path,
        payload=payload,
    )

    if not isinstance(result.get("account"), dict):
        raise OperationalConnectionError(
            "تعذر تأكيد نتيجة الحفظ. "
            "تحققي من قائمة المستخدمين قبل إعادة المحاولة."
        )

    return result["account"]


def reset_management_password(user_id, password1, password2):
    return management_request(
        f"users/{int(user_id)}/password/",
        payload={
            "new_password1": password1,
            "new_password2": password2,
        },
    )
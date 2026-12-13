"""Apply CityVoice manager login changes to an existing checkout. No DB writes."""

import ast
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path


# Generated from the reviewed code files.
CONTENTS = {'manager_identity_models.py': 'import uuid\n'
                               '\n'
                               'from django.conf import settings\n'
                               'from django.db import models\n'
                               '\n'
                               '\n'
                               'class OperationalManagerIdentity(models.Model):\n'
                               '    user = models.OneToOneField(\n'
                               '        settings.AUTH_USER_MODEL,\n'
                               '        on_delete=models.CASCADE,\n'
                               '        related_name="operational_manager_identity",\n'
                               '    )\n'
                               '    operational_user_id = models.PositiveBigIntegerField(unique=True)\n'
                               '    session_nonce = models.UUIDField(default=uuid.uuid4, editable=False)\n'
                               '\n'
                               '    class Meta:\n'
                               '        verbose_name = "ربط حساب المدير"\n'
                               '        verbose_name_plural = "روابط حسابات المديرين"\n'
                               '\n'
                               '    def __str__(self):\n'
                               '        return self.user.get_username()\n',
 'manager_client.py': 'import re\n'
                      '\n'
                      'from .operational_client import (\n'
                      '    OperationalConnectionError,\n'
                      '    management_request,\n'
                      ')\n'
                      '\n'
                      '\n'
                      'def _manager_from_response(data, expected_id=None):\n'
                      '    if data.get("authenticated") is False:\n'
                      '        return None\n'
                      '\n'
                      '    manager = data.get("manager")\n'
                      '    valid = (\n'
                      '        data.get("authenticated") is True\n'
                      '        and isinstance(manager, dict)\n'
                      '        and type(manager.get("id")) is int\n'
                      '        and manager["id"] > 0\n'
                      '        and manager.get("role") == "municipal_manager"\n'
                      '        and manager.get("is_active") is True\n'
                      '        and isinstance(manager.get("session_stamp"), str)\n'
                      '        and re.fullmatch(r"[0-9a-f]{64}", manager["session_stamp"]) is not None\n'
                      '    )\n'
                      '\n'
                      '    if valid:\n'
                      '        for name, limit in (\n'
                      '            ("username", 150), ("first_name", 150),\n'
                      '            ("last_name", 150), ("email", 254),\n'
                      '        ):\n'
                      '            value = manager.get(name)\n'
                      '            if not isinstance(value, str) or len(value) > limit:\n'
                      '                valid = False\n'
                      '                break\n'
                      '\n'
                      '    if not valid or not manager["username"].strip():\n'
                      '        raise OperationalConnectionError("تعذر التحقق من بيانات حساب المدير.")\n'
                      '\n'
                      '    if expected_id is not None and manager["id"] != expected_id:\n'
                      '        raise OperationalConnectionError("تعذر تأكيد هوية حساب المدير.")\n'
                      '\n'
                      '    return manager\n'
                      '\n'
                      '\n'
                      'def authenticate_manager(username, password):\n'
                      '    return _manager_from_response(management_request(\n'
                      '        "auth/manager/",\n'
                      '        payload={"username": username, "password": password},\n'
                      '    ))\n'
                      '\n'
                      '\n'
                      'def get_manager_identity(manager_id):\n'
                      '    manager_id = int(manager_id)\n'
                      '    return _manager_from_response(\n'
                      '        management_request(f"auth/manager/{manager_id}/"),\n'
                      '        expected_id=manager_id,\n'
                      '    )\n',
 'manager_backends.py': 'import logging\n'
                        'import uuid\n'
                        '\n'
                        'from django.contrib.auth import get_user_model\n'
                        'from django.contrib.auth.backends import ModelBackend\n'
                        'from django.contrib.auth.models import Group\n'
                        'from django.core.exceptions import ValidationError\n'
                        'from django.db import IntegrityError, transaction\n'
                        'from django.views.decorators.debug import sensitive_variables\n'
                        '\n'
                        'from .access import MANAGER_GROUP\n'
                        'from .manager_client import authenticate_manager, get_manager_identity\n'
                        'from .models import OperationalManagerIdentity\n'
                        'from .operational_client import (\n'
                        '    OperationalConnectionError,\n'
                        '    OperationalValidationError,\n'
                        ')\n'
                        '\n'
                        '\n'
                        'logger = logging.getLogger(__name__)\n'
                        'REMOTE_PASSWORD_PREFIX = "!cityvoice-manager:"\n'
                        '\n'
                        '\n'
                        'class LocalAccountBackend(ModelBackend):\n'
                        '    """Keep existing local administrators; mapped managers use remote '
                        'validation."""\n'
                        '\n'
                        '    @sensitive_variables("password", "kwargs")\n'
                        '    def authenticate(self, request, username=None, password=None, **kwargs):\n'
                        '        User = get_user_model()\n'
                        '        identifier = username if username is not None else '
                        'kwargs.get(User.USERNAME_FIELD)\n'
                        '        if identifier is not None and OperationalManagerIdentity.objects.filter(\n'
                        '            user__username=identifier,\n'
                        '        ).exists():\n'
                        '            return None\n'
                        '        return super().authenticate(request, username=username, password=password, '
                        '**kwargs)\n'
                        '\n'
                        '    def get_user(self, user_id):\n'
                        '        if OperationalManagerIdentity.objects.filter(user_id=user_id).exists():\n'
                        '            return None\n'
                        '        return super().get_user(user_id)\n'
                        '\n'
                        '\n'
                        'class MunicipalManagerBackend(ModelBackend):\n'
                        '    def _synchronize(self, profile):\n'
                        '        User = get_user_model()\n'
                        '\n'
                        '        with transaction.atomic():\n'
                        '            link = (\n'
                        '                OperationalManagerIdentity.objects.select_for_update()\n'
                        '                .filter(operational_user_id=profile["id"]).first()\n'
                        '            )\n'
                        '            user = (\n'
                        '                User.objects.select_for_update().get(pk=link.user_id)\n'
                        '                if link else User()\n'
                        '            )\n'
                        '            session_nonce = link.session_nonce if link else uuid.uuid4()\n'
                        '\n'
                        '            conflict = User.objects.filter(username__iexact=profile["username"])\n'
                        '            if user.pk is not None:\n'
                        '                conflict = conflict.exclude(pk=user.pk)\n'
                        '            if conflict.exists():\n'
                        '                raise ValidationError(\n'
                        '                    "اسم المستخدم يتعارض مع حساب إداري موجود. غيّر اسم الحساب ثم '
                        'حاول مجددًا.",\n'
                        '                    code="manager_username_conflict",\n'
                        '                )\n'
                        '\n'
                        '            values = {\n'
                        '                "username": profile["username"],\n'
                        '                "first_name": profile["first_name"],\n'
                        '                "last_name": profile["last_name"],\n'
                        '                "email": profile["email"],\n'
                        '                "is_active": True,\n'
                        '                "is_staff": False,\n'
                        '                "is_superuser": False,\n'
                        '                # An unusable password containing only an opaque session stamp.\n'
                        '                # No password or source password hash is copied here.\n'
                        '                "password": (\n'
                        '                    REMOTE_PASSWORD_PREFIX + profile["session_stamp"]\n'
                        '                    + ":" + session_nonce.hex\n'
                        '                ),\n'
                        '            }\n'
                        '            changed = [name for name, value in values.items() if getattr(user, '
                        'name) != value]\n'
                        '            for name, value in values.items():\n'
                        '                setattr(user, name, value)\n'
                        '\n'
                        '            if user.pk is None:\n'
                        '                user.save()\n'
                        '            elif changed:\n'
                        '                user.save(update_fields=changed)\n'
                        '\n'
                        '            if link is None:\n'
                        '                OperationalManagerIdentity.objects.create(\n'
                        '                    user=user, operational_user_id=profile["id"],\n'
                        '                    session_nonce=session_nonce,\n'
                        '                )\n'
                        '\n'
                        '            group, _ = Group.objects.get_or_create(name=MANAGER_GROUP)\n'
                        '            if not user.groups.filter(pk=group.pk).exists():\n'
                        '                user.groups.add(group)\n'
                        '\n'
                        '            return user\n'
                        '\n'
                        '    @sensitive_variables("password", "kwargs")\n'
                        '    def authenticate(self, request, username=None, password=None, **kwargs):\n'
                        '        if not isinstance(username, str) or not isinstance(password, str):\n'
                        '            return None\n'
                        '        username = username.strip()\n'
                        '        if not username or not password:\n'
                        '            return None\n'
                        '\n'
                        '        # Existing independent accounts, especially analytics_admin, are never\n'
                        '        # converted into remote accounts just because their usernames match.\n'
                        '        if get_user_model().objects.filter(\n'
                        '            username__iexact=username,\n'
                        '            operational_manager_identity__isnull=True,\n'
                        '        ).exists():\n'
                        '            return None\n'
                        '\n'
                        '        try:\n'
                        '            profile = authenticate_manager(username, password)\n'
                        '        except (OperationalConnectionError, OperationalValidationError) as exc:\n'
                        '            raise ValidationError(\n'
                        '                "تعذر التحقق من حساب المدير الآن. تأكد من تشغيل الخدمة ثم أعد '
                        'المحاولة.",\n'
                        '                code="manager_service_unavailable",\n'
                        '            ) from exc\n'
                        '\n'
                        '        if profile is None:\n'
                        '            return None\n'
                        '\n'
                        '        try:\n'
                        '            return self._synchronize(profile)\n'
                        '        except IntegrityError as exc:\n'
                        '            raise ValidationError(\n'
                        '                "تعذر إكمال تسجيل الدخول. أعد المحاولة.",\n'
                        '                code="manager_identity_conflict",\n'
                        '            ) from exc\n'
                        '\n'
                        '    def get_user(self, user_id):\n'
                        '        link = (\n'
                        '            OperationalManagerIdentity.objects.select_related("user")\n'
                        '            .filter(user_id=user_id).first()\n'
                        '        )\n'
                        '        if link is None or not link.user.is_active:\n'
                        '            return None\n'
                        '\n'
                        '        try:\n'
                        '            profile = get_manager_identity(link.operational_user_id)\n'
                        '        except (OperationalConnectionError, OperationalValidationError):\n'
                        '            # Never allow a linked account to fall back to local permissions\n'
                        '            # when its current role cannot be verified.\n'
                        '            return None\n'
                        '\n'
                        '        if profile is None:\n'
                        '            with transaction.atomic():\n'
                        '                link = '
                        'OperationalManagerIdentity.objects.select_for_update().get(pk=link.pk)\n'
                        '                user = '
                        'get_user_model().objects.select_for_update().get(pk=user_id)\n'
                        '                link.session_nonce = uuid.uuid4()\n'
                        '                link.save(update_fields=["session_nonce"])\n'
                        '                user.is_active = False\n'
                        '                user.set_unusable_password()\n'
                        '                user.save(update_fields=["is_active", "password"])\n'
                        '                user.groups.remove(*user.groups.filter(name=MANAGER_GROUP))\n'
                        '            return None\n'
                        '\n'
                        '        try:\n'
                        "            # Django compares the returned user's session auth hash with the\n"
                        "            # session's stored hash. A changed password stamp invalidates it.\n"
                        '            return self._synchronize(profile)\n'
                        '        except (ValidationError, IntegrityError):\n'
                        '            logger.warning("Unable to synchronize manager identity for local user '
                        '%s", user_id)\n'
                        '            return None\n',
 'manager_api_block.py': 'def manager_authentication_payload(account):\n'
                         '    if (\n'
                         '        account is None\n'
                         '        or not account.is_active\n'
                         '        or account.role != "municipal_manager"\n'
                         '    ):\n'
                         '        return {"authenticated": False}\n'
                         '\n'
                         '    stamp = salted_hmac(\n'
                         '        "cityvoice.manager.session.v1",\n'
                         '        f"{account.pk}:{account.password}:{account.role}:{account.is_active}",\n'
                         '        algorithm="sha256",\n'
                         '    ).hexdigest()\n'
                         '\n'
                         '    return {\n'
                         '        "authenticated": True,\n'
                         '        "manager": {\n'
                         '            "id": account.pk,\n'
                         '            "username": account.username,\n'
                         '            "first_name": account.first_name,\n'
                         '            "last_name": account.last_name,\n'
                         '            "email": account.email,\n'
                         '            "role": account.role,\n'
                         '            "is_active": account.is_active,\n'
                         '            "session_stamp": stamp,\n'
                         '        },\n'
                         '    }\n'
                         '\n'
                         '\n'
                         '@csrf_exempt\n'
                         '@never_cache\n'
                         '@require_POST\n'
                         '@sensitive_variables("payload", "password")\n'
                         'def authenticate_management_manager(request):\n'
                         '    authorization_error = authorize_management_request(request)\n'
                         '    if authorization_error is not None:\n'
                         '        return authorization_error\n'
                         '\n'
                         '    payload, error_response = read_payload(request)\n'
                         '    if error_response is not None:\n'
                         '        return error_response\n'
                         '\n'
                         '    username = payload.get("username")\n'
                         '    password = payload.get("password")\n'
                         '    if not isinstance(username, str) or not isinstance(password, str):\n'
                         '        return JsonResponse({"authenticated": False})\n'
                         '\n'
                         '    username = username.strip()\n'
                         '    if not username or not password:\n'
                         '        return JsonResponse({"authenticated": False})\n'
                         '\n'
                         '    account = authenticate(request=request, username=username, password=password)\n'
                         '    data = manager_authentication_payload(account)\n'
                         '    if data["authenticated"]:\n'
                         '        User.objects.filter(pk=account.pk).update(last_login=timezone.now())\n'
                         '    return JsonResponse(data, json_dumps_params={"ensure_ascii": False})\n'
                         '\n'
                         '\n'
                         '@never_cache\n'
                         '@require_GET\n'
                         'def management_manager_identity(request, user_id):\n'
                         '    authorization_error = authorize_management_request(request)\n'
                         '    if authorization_error is not None:\n'
                         '        return authorization_error\n'
                         '\n'
                         '    account = User.objects.filter(pk=user_id).first()\n'
                         '    return JsonResponse(\n'
                         '        manager_authentication_payload(account),\n'
                         '        json_dumps_params={"ensure_ascii": False},\n'
                         '    )\n'}


def read_text(path):
    return path.read_text(encoding="utf-8-sig")


def function_span(node, lines):
    start = min([node.lineno] + [d.lineno for d in node.decorator_list]) - 1
    return sum(map(len, lines[:start])), sum(map(len, lines[:node.end_lineno]))


def patch_api(source):
    tree = ast.parse(source)
    names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    if not {"read_payload", "save_operational_account"}.issubset(names):
        raise ValueError("The operational accounts API is not the expected version.")
    if "management_manager_identity" in names:
        if "manager_authentication_payload" not in names:
            raise ValueError("An unrelated manager identity endpoint already exists.")
        return source
    old = next((n for n in tree.body if isinstance(n, ast.FunctionDef)
                and n.name == "authenticate_management_manager"), None)
    block = CONTENTS["manager_api_block.py"].rstrip() + "\n"
    if old:
        lines = source.splitlines(keepends=True)
        start, end = function_span(old, lines)
        source = source[:start] + block + source[end:]
    else:
        source = source.rstrip() + "\n\n\n" + block
    return (
        "from django.contrib.auth import authenticate\n"
        "from django.utils import timezone\n"
        "from django.utils.crypto import salted_hmac\n"
        "from django.views.decorators.debug import sensitive_variables\n"
        "from django.views.decorators.http import require_GET, require_POST\n\n"
        + source
    )


def patch_urls(source):
    tree = ast.parse(source)
    entry = next((n for n in tree.body if isinstance(n, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == "urlpatterns"
                          for t in n.targets)), None)
    if entry is None or not isinstance(entry.value, ast.List):
        raise ValueError("Expected a urlpatterns list in maintenance/management_urls.py.")
    routes = {
        n.args[0].value for n in entry.value.elts
        if isinstance(n, ast.Call) and n.args
        and isinstance(n.args[0], ast.Constant)
    }
    missing = []
    if "auth/manager/" not in routes:
        missing.append('    path("auth/manager/", account_management_api.authenticate_management_manager, name="manager_authenticate"),')
    if "auth/manager/<int:user_id>/" not in routes:
        missing.append('    path("auth/manager/<int:user_id>/", account_management_api.management_manager_identity, name="manager_identity"),')
    if not missing:
        return source
    if "account_management_api" not in source:
        raise ValueError("Expected the existing account_management_api import alias.")
    lines = source.splitlines(keepends=True)
    end = sum(map(len, lines[:entry.value.end_lineno - 1]))
    end += len(lines[entry.value.end_lineno - 1].encode("utf-8")[:entry.value.end_col_offset - 1].decode("utf-8"))
    return source[:end] + "\n" + "\n".join(missing) + "\n" + source[end:]


def node_start(node, lines):
    return sum(map(len, lines[:node.lineno - 1])) + len(
        lines[node.lineno - 1].encode("utf-8")[:node.col_offset].decode("utf-8")
    )


def node_end(node, lines):
    return sum(map(len, lines[:node.end_lineno - 1])) + len(
        lines[node.end_lineno - 1].encode("utf-8")[:node.end_col_offset].decode("utf-8")
    )


def patch_accounts(source):
    tree = ast.parse(source)
    functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    if not {"users", "account"}.issubset(functions):
        raise ValueError("The account views file is not the expected version.")
    if "# CityVoice manager identity guards" in source:
        return source
    lines = source.splitlines(keepends=True)
    replacements = []
    users = functions["users"]
    for node in ast.walk(users):
        if (isinstance(node, ast.Attribute) and node.attr == "objects"
                and isinstance(node.value, ast.Name) and node.value.id == "User"):
            replacements.append((node_start(node, lines), node_end(node, lines),
                "User.objects.filter(operational_manager_identity__isnull=True)"))

    account = functions["account"]
    guard = account.body[0]
    if not isinstance(guard, ast.If) or not any(isinstance(n, ast.Raise) for n in ast.walk(guard)):
        raise ValueError("The manager authorization guard was not found.")
    insertion = sum(map(len, lines[:guard.end_lineno]))
    replacements.append((insertion, insertion,
        '    # CityVoice manager identity guards\n'
        '    if pk is None:\n'
        '        return redirect("analytical_auth:staff_create")\n'))

    for node in ast.walk(account):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "get_object_or_404" and node.args
                and isinstance(node.args[0], ast.Name) and node.args[0].id == "User"):
            target = node.args[0]
            replacements.append((node_start(target, lines), node_end(target, lines),
                "User.objects.filter(operational_manager_identity__isnull=True)"))

    labels = {
        "مدير التحليلات": "مدير",
        "محلل بيانات": "دون دور معتمد",
        "محلل بيانات ": "دون دور معتمد",
        "إضافة محلل بيانات": "إضافة مستخدم",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in labels:
            replacements.append((node_start(node, lines), node_end(node, lines), repr(labels[node.value])))
    for start, end, value in sorted(replacements, reverse=True):
        source = source[:start] + value + source[end:]
    return source


def main():
    root = Path.cwd()
    required = [
        "operational_system/manage.py",
        "analytical_system/manage.py",
        "operational_system/accounts/management_api.py",
        "operational_system/maintenance/management_urls.py",
        "analytical_system/dashboards/models.py",
        "analytical_system/dashboards/account_views.py",
        "analytical_system/analytical_config/settings.py",
    ]
    missing = [name for name in required if not (root / name).is_file()]
    if missing:
        raise ValueError("Run from the CityVoice root folder. Missing: " + ", ".join(missing))

    changes = {}

    def plan(name, value):
        path = root / name
        original = read_text(path) if path.exists() else None
        if original != value:
            if path.suffix == ".py":
                ast.parse(value, filename=name)
            changes[name] = value

    api = "operational_system/accounts/management_api.py"
    urls = "operational_system/maintenance/management_urls.py"
    accounts = "analytical_system/dashboards/account_views.py"
    plan(api, patch_api(read_text(root / api)))
    plan(urls, patch_urls(read_text(root / urls)))
    plan(accounts, patch_accounts(read_text(root / accounts)))

    models = "analytical_system/dashboards/models.py"
    source = read_text(root / models)
    if "class OperationalManagerIdentity(" not in source:
        plan(models, source.rstrip() + "\n\n" + CONTENTS["manager_identity_models.py"])

    for filename in ("manager_client.py", "manager_backends.py"):
        name = "analytical_system/dashboards/" + filename
        path = root / name
        if path.exists() and read_text(path) != CONTENTS[filename]:
            raise ValueError("Refusing to overwrite an unrelated existing file: " + name)
        plan(name, CONTENTS[filename])

    settings = "analytical_system/analytical_config/settings.py"
    source = read_text(root / settings)
    marker = "# CityVoice unified manager login"
    if marker not in source:
        source = source.rstrip() + '\n\n' + marker + '\n' + (
            'AUTHENTICATION_BACKENDS = [\n'
            '    "dashboards.manager_backends.LocalAccountBackend",\n'
            '    "dashboards.manager_backends.MunicipalManagerBackend",\n'
            ']\n'
            'SESSION_COOKIE_NAME = "cityvoice_admin_session"\n'
        )
        plan(settings, source)

    lamp_auth = "analytical_system/dashboards/lamp_auth.py"
    if (root / lamp_auth).exists():
        source = read_text(root / lamp_auth)
        plan(lamp_auth, source.replace(
            "هذا الحساب غير مخوّل بالدخول إلى النظام التحليلي.",
            "هذا الحساب غير مخوّل بالدخول إلى لوحة الإدارة.",
        ))

    ignored = ".cityvoice_backups/"
    gitignore = read_text(root / ".gitignore") if (root / ".gitignore").exists() else ""
    if ignored not in gitignore.splitlines():
        plan(".gitignore", gitignore.rstrip() + "\n" + ignored + "\n")

    if not changes:
        print("Manager login update is already applied. No files changed.")
        return

    backup = root / ".cityvoice_backups" / datetime.now(timezone.utc).strftime("manager_login_%Y%m%d_%H%M%S_%f")
    backup.mkdir(parents=True)
    existed = {}
    for name in changes:
        path = root / name
        existed[name] = path.exists()
        if path.exists():
            saved = backup / name
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, saved)
    (backup / "changed_files.json").write_text(
        json.dumps(existed, indent=2), encoding="utf-8",
    )

    try:
        for name, value in changes.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value, encoding="utf-8")
    except Exception:
        for name, was_present in existed.items():
            if was_present:
                shutil.copy2(backup / name, root / name)
            else:
                (root / name).unlink(missing_ok=True)
        raise

    print("Manager login code updated successfully.")
    print("Backup:", backup)
    print("Changed files:", len(changes))
    print("Next: run analytical makemigrations dashboards, migrate, and both system checks.")
    print("No database records were deleted or changed by this script.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, SyntaxError, OSError) as exc:
        raise SystemExit("Update stopped: " + str(exc)) from exc

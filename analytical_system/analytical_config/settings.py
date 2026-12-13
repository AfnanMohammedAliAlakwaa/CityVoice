import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv


# مسار مجلد analytical_system.
BASE_DIR = Path(__file__).resolve().parent.parent

# قراءة ملف .env الموجود في مجلد CityVoice.
load_dotenv(BASE_DIR.parent / ".env")


# إعدادات المكتبات الجغرافية.
GDAL_LIBRARY_PATH = os.getenv("GDAL_LIBRARY_PATH")
GEOS_LIBRARY_PATH = os.getenv("GEOS_LIBRARY_PATH")


# المفتاح الخاص بالنظام التحليلي.
SECRET_KEY = os.getenv("ANALYTICAL_SECRET_KEY")

if not SECRET_KEY:
    raise ImproperlyConfigured(
        "أضيفي ANALYTICAL_SECRET_KEY إلى ملف .env "
        "الموجود في مجلد CityVoice."
    )


# إعداد التطوير المحلي.
DEBUG = True

ALLOWED_HOSTS = [
    "127.0.0.1",
    "localhost",
    "[::1]",
]


# التطبيقات.
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.gis",

    # تطبيقات النظام التحليلي.
    "warehouse",
    "dashboards",
    "kpis",
    "spatial_analysis",
    "recommendations",
    "findings",
]


MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]


ROOT_URLCONF = "analytical_config.urls"


# قوالب HTML.
TEMPLATES = [
    {
        "BACKEND": (
            "django.template.backends.django.DjangoTemplates"
        ),
        "DIRS": [
            BASE_DIR / "templates",
        ],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]


WSGI_APPLICATION = "analytical_config.wsgi.application"


# قاعدة بيانات المستودع.
DATABASES = {
    "default": {
        "ENGINE": "django.contrib.gis.db.backends.postgis",
        "NAME": os.getenv(
            "ANALYTICAL_DB_NAME",
            "cityvoice_warehouse",
        ),
        "USER": os.getenv(
            "ANALYTICAL_DB_USER",
            "postgres",
        ),
        "PASSWORD": os.getenv(
            "ANALYTICAL_DB_PASSWORD",
        ),
        "HOST": os.getenv(
            "ANALYTICAL_DB_HOST",
            "localhost",
        ),
        "PORT": os.getenv(
            "ANALYTICAL_DB_PORT",
            "5432",
        ),
    },
}


# التحقق من كلمات المرور.
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": (
            "django.contrib.auth.password_validation."
            "UserAttributeSimilarityValidator"
        ),
    },
    {
        "NAME": (
            "django.contrib.auth.password_validation."
            "MinimumLengthValidator"
        ),
    },
    {
        "NAME": (
            "django.contrib.auth.password_validation."
            "CommonPasswordValidator"
        ),
    },
    {
        "NAME": (
            "django.contrib.auth.password_validation."
            "NumericPasswordValidator"
        ),
    },
]


# اللغة والتوقيت.
LANGUAGE_CODE = "ar"

TIME_ZONE = "Asia/Aden"

USE_I18N = True

USE_TZ = True


# ملفات CSS وJavaScript.
STATIC_URL = "/static/"

STATIC_ROOT = BASE_DIR / "staticfiles"


# فصل جلسة النظام التحليلي عن النظام التشغيلي.
SESSION_COOKIE_NAME = "cityvoice_analytics_sessionid"

CSRF_COOKIE_NAME = "cityvoice_analytics_csrftoken"


# سنضيف المسارات المقابلة عند تجهيز صفحة الدخول.
LOGIN_URL = "analytical_auth:login"

LOGIN_REDIRECT_URL = "analytical_auth:dashboard"

LOGOUT_REDIRECT_URL = "analytical_auth:login"


DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# CityVoice unified manager login
AUTHENTICATION_BACKENDS = [
    "dashboards.manager_backends.LocalAccountBackend",
    "dashboards.manager_backends.MunicipalManagerBackend",
]
SESSION_COOKIE_NAME = "cityvoice_admin_session"

if not globals().get("MEDIA_URL"):
    MEDIA_URL = "/media/"

if not globals().get("MEDIA_ROOT"):
    MEDIA_ROOT = BASE_DIR / "media"
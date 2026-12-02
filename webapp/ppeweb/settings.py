"""Django settings for the Smart PPE web app (S8 demo, local network only).

Runtime data never lives in the repo folder (DECISIONS 2026-11-30 S8 report 1 Q2 A): the SQLite database, the
Django secret key (generated on first start), the demo passwords and the demo hub tokens are kept in
%LOCALAPPDATA%/SmartPPE/webapp (override with the environment variable PPE_VAR).
"""
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent          # webapp/
REPO_DIR = BASE_DIR.parent
VAR_DIR = Path(os.environ.get("PPE_VAR") or Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
               / "SmartPPE" / "webapp")
VAR_DIR.mkdir(parents=True, exist_ok=True)
FRONTEND_DIST = BASE_DIR / "frontend" / "dist"
UPLINK_SCHEMA = REPO_DIR / "tools" / "schema" / "uplink.schema.json"


def _secret_key():
    p = VAR_DIR / "secret_key"
    if not p.exists():
        p.write_text(secrets.token_urlsafe(50), encoding="utf-8")
    return p.read_text(encoding="utf-8").strip()


SECRET_KEY = os.environ.get("PPE_SECRET_KEY") or _secret_key()
DEBUG = os.environ.get("PPE_DEBUG") == "1"
ALLOWED_HOSTS = ["127.0.0.1", "localhost"] + [h for h in os.environ.get("PPE_HOSTS", "").split(",") if h]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "core",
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

ROOT_URLCONF = "ppeweb.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
WSGI_APPLICATION = "ppeweb.wsgi.application"

DATABASES = {"default": {
    "ENGINE": "django.db.backends.sqlite3",
    "NAME": os.environ.get("PPE_DB") or str(VAR_DIR / "ppeweb.sqlite3"),
    "OPTIONS": {"timeout": 20},
}}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"          # stored in UTC; the browser shows local time; report periods use the PC's local time
USE_I18N = False
USE_TZ = True
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

SESSION_COOKIE_AGE = 8 * 3600          # one shift
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.SessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "UNAUTHENTICATED_USER": None,
}

# Rules the code needs (FR-63, spec 3.1)
HUB_SILENT_S = 180
TICK_S = 1.0

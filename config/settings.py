"""Configuración de Django. Los valores vienen de ``core.settings``; aquí solo se traducen."""

import os
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from core import master_key
from core.cipher import Purpose
from core.master_key import MasterKeyMissing
from core.settings import Settings, load

KRONLLM = load(os.environ)


def _database(settings: Settings) -> dict[str, Any]:
    if (server := settings.postgresql) is None:
        return {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": settings.data_dir / "kronllm.sqlite3",
            "OPTIONS": {
                "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
                "transaction_mode": "IMMEDIATE",
                "timeout": 20,  # segundos de espera si otro proceso está escribiendo
            },
        }
    return {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": server.host,
        "PORT": server.port,
        "NAME": server.name,
        "USER": server.user,
        "PASSWORD": server.password.reveal(),
        "OPTIONS": {"connect_timeout": "5", **server.options},
    }


def _signing_keys(settings: Settings) -> list[str]:
    try:
        keyring = master_key.load(settings)
    except MasterKeyMissing:
        # Antes de instalar no la hay. Vacía, Django falla en cuanto algo quiera firmar.
        return [""]
    return [key.derive(Purpose.DJANGO).hex() for key in keyring.keys]


# Tras una rotación, las anteriores siguen abriendo sesiones hasta que se retiran.
SECRET_KEY, *SECRET_KEY_FALLBACKS = _signing_keys(KRONLLM)
DATABASES = {"default": _database(KRONLLM)}
INSTALLED_APPS = [
    "access",
    "audit",
    "catalog",
    "console",
    "installation",
    "tenancy",
    "usage",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
]

# Del plano de control. El de datos no pasa por aquí (ADR-02).
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Toda página exige sesión salvo que diga lo contrario.
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "console.security.Headers",
]
LOGIN_URL = "/login/"
ROOT_URLCONF = "console.urls"
# Las URL sin barra final no se redirigen: cada ruta tiene una forma.
APPEND_SLASH = False
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.template.context_processors.csrf",
                "django.contrib.auth.context_processors.auth",
            ],
        },
    }
]

AUTH_USER_MODEL = "access.User"
# Es una de las opciones de OWASP (N=2^14, r=8, p=5) y no añade ninguna dependencia.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.ScryptPasswordHasher"]
_VALIDATION = "django.contrib.auth.password_validation"
AUTH_PASSWORD_VALIDATORS: list[dict[str, Any]] = [
    # Lo que pide NIST SP 800-63B-4 cuando no hay segundo factor (ADR-15).
    {"NAME": f"{_VALIDATION}.MinimumLengthValidator", "OPTIONS": {"min_length": 15}},
    {
        "NAME": f"{_VALIDATION}.UserAttributeSimilarityValidator",
        "OPTIONS": {"user_attributes": ("email", "name")},
    },
    {"NAME": f"{_VALIDATION}.CommonPasswordValidator"},
]

# HTTPS lo dice la configuración, no la petición. Con «__Host-», otro subdominio no puede poner
# la cookie; el navegador solo lo admite con Secure.
_url = urlsplit(KRONLLM.public_url or "")
_https = _url.scheme == "https"
_prefix = "__Host-" if _https else ""
ALLOWED_HOSTS = [_url.netloc.rpartition(":")[0] if _url.port else _url.netloc]
if KRONLLM.public_url is None:
    ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
CSRF_TRUSTED_ORIGINS = [KRONLLM.public_url] if KRONLLM.public_url else []
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = _https
SESSION_COOKIE_NAME = f"{_prefix}kronllm_session"
CSRF_COOKIE_NAME = f"{_prefix}kronllm_csrf"
CSRF_COOKIE_HTTPONLY = True
# Desde que se entra, se use o no: una sesión robada también caduca.
SESSION_COOKIE_AGE = int(timedelta(hours=12).total_seconds())
X_FRAME_OPTIONS = "DENY"

LANGUAGE_CODE = "es"
TIME_ZONE = "UTC"
USE_TZ = True

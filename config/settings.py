import os
from pathlib import Path
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.getenv("SECRET_KEY", "dev-only-secret-change-before-production-0123456789-abcdef")
DEBUG = os.getenv("DEBUG", "0") == "1"
# Django's static host validation cannot include domains added later through the
# manager. HostRoutingMiddleware checks both these hosts and verified domains.
ROUTING_ALLOWED_HOSTS = [x.strip().lower() for x in os.getenv("ALLOWED_HOSTS", "localhost,127.0.0.1,.localhost").split(",") if x.strip()]
ALLOWED_HOSTS = ["*"]
CSRF_TRUSTED_ORIGINS = [x.strip() for x in os.getenv("CSRF_TRUSTED_ORIGINS", "http://localhost:8000").split(",") if x.strip()]

INSTALLED_APPS = [
    "django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles",
    "django.contrib.sites", "allauth", "allauth.account", "allauth.socialaccount",
    "allauth.socialaccount.providers.google", "django_celery_beat",
    "users", "pages", "commerce", "automations", "bookings", "integrations",
]

MIDDLEWARE = [
    "pages.middleware.HostRoutingMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request", "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages", "django.template.context_processors.i18n",
        "config.context_processors.app_config",
    ]},
}]
WSGI_APPLICATION = "config.wsgi.application"

db_url = os.getenv("DATABASE_URL", "sqlite:///db.sqlite3")
if db_url.startswith("postgres"):
    parsed = urlparse(db_url)
    DATABASES = {"default": {"ENGINE": "django.db.backends.postgresql", "NAME": parsed.path.lstrip("/"),
        "USER": parsed.username, "PASSWORD": parsed.password, "HOST": parsed.hostname, "PORT": parsed.port or 5432}}
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]
LANGUAGE_CODE = "en"
LANGUAGES = [("en", "English"), ("zh-hans", "简体中文")]
LOCALE_PATHS = [BASE_DIR / "locale"]
TIME_ZONE = "Asia/Kuala_Lumpur"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {"staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"}}
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
PUBLISHED_ROOT = BASE_DIR / "published"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
SITE_ID = 1

AUTHENTICATION_BACKENDS = ["users.auth.AllowlistedGoogleBackend", "allauth.account.auth_backends.AuthenticationBackend"]
ACCOUNT_LOGIN_METHODS = {"email"}
ACCOUNT_SIGNUP_FIELDS = ["email*", "password1*", "password2*"]
ACCOUNT_ADAPTER = "users.adapter.AllowlistAccountAdapter"
SOCIALACCOUNT_ADAPTER = "users.adapter.AllowlistSocialAccountAdapter"
SOCIALACCOUNT_LOGIN_ON_GET = True
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
SOCIALACCOUNT_PROVIDERS = {"google": {
    "SCOPE": ["profile", "email"],
    "AUTH_PARAMS": {"access_type": "online"},
}}
if GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET:
    SOCIALACCOUNT_PROVIDERS["google"]["APP"] = {
        "client_id": GOOGLE_CLIENT_ID, "secret": GOOGLE_CLIENT_SECRET, "key": "",
    }
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/accounts/login/"

EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = os.getenv("EMAIL_HOST", "localhost")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "25"))
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "0").strip().lower() in {"1", "true", "yes", "on"}
EMAIL_TIMEOUT = int(os.getenv("EMAIL_TIMEOUT", "30"))
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "Cosmic135 <support@cosmic135.com>")

CELERY_BROKER_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
CELERY_RESULT_BACKEND = CELERY_BROKER_URL
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_TIMEZONE = TIME_ZONE
# Reminder tasks can remain scheduled for seven days. Redis' default one-hour
# visibility timeout causes those ETA tasks to be redelivered every hour, so
# keep unacknowledged scheduled tasks invisible for eight days instead.
CELERY_VISIBILITY_TIMEOUT = int(os.getenv("CELERY_VISIBILITY_TIMEOUT", "691200"))
CELERY_BROKER_TRANSPORT_OPTIONS = {"visibility_timeout": CELERY_VISIBILITY_TIMEOUT}
CELERY_RESULT_BACKEND_TRANSPORT_OPTIONS = {"visibility_timeout": CELERY_VISIBILITY_TIMEOUT}
BOOKINGS_ENABLED = os.getenv("BOOKINGS_ENABLED", "0") == "1"
CELERY_BEAT_SCHEDULE = {
    "dispatch-pending-ad-conversions": {
        "task": "commerce.tasks.dispatch_pending_ad_conversions", "schedule": 300.0,
    },
    "sync-stripe-payment-history": {
        "task": "commerce.tasks.sync_stripe_payment_history", "schedule": 900.0,
    },
}
if BOOKINGS_ENABLED:
    CELERY_BEAT_SCHEDULE.update({
        "clear-expired-booking-holds": {
            "task": "bookings.tasks.clear_expired_slot_holds", "schedule": 300.0,
        },
        "reconcile-google-bookings": {
            "task": "bookings.tasks.reconcile_google_bookings", "schedule": 900.0,
        },
    })

MANAGER_HOST = os.getenv("MANAGER_HOST", "manager.cosmic135.com")
PUBLIC_ROOT_HOST = os.getenv("PUBLIC_ROOT_HOST", "go.cosmic135.com")
PREVIEW_HOST = os.getenv("PREVIEW_HOST", "preview.go.cosmic135.com")
CUSTOM_DOMAIN_CNAME_TARGET = os.getenv("CUSTOM_DOMAIN_CNAME_TARGET", PUBLIC_ROOT_HOST).lower().rstrip(".")
STRIPE_MODE = os.getenv("STRIPE_MODE", "test").strip().lower()
if STRIPE_MODE not in {"test", "live"}:
    raise ValueError("STRIPE_MODE must be either 'test' or 'live'.")
STRIPE_TEST_SECRET_KEY = os.getenv("STRIPE_TEST_SECRET_KEY", "")
STRIPE_LIVE_SECRET_KEY = os.getenv("STRIPE_LIVE_SECRET_KEY", "")
STRIPE_TEST_WEBHOOK_SECRET = os.getenv("STRIPE_TEST_WEBHOOK_SECRET", "")
STRIPE_LIVE_WEBHOOK_SECRET = os.getenv("STRIPE_LIVE_WEBHOOK_SECRET", "")
# Legacy names remain supported so existing deployments do not break.
STRIPE_SECRET_KEY = (
    STRIPE_TEST_SECRET_KEY if STRIPE_MODE == "test" else STRIPE_LIVE_SECRET_KEY
) or os.getenv("STRIPE_SECRET_KEY", "")
STRIPE_WEBHOOK_SECRET = (
    STRIPE_TEST_WEBHOOK_SECRET if STRIPE_MODE == "test" else STRIPE_LIVE_WEBHOOK_SECRET
) or os.getenv("STRIPE_WEBHOOK_SECRET", "")
STRIPE_WEBHOOK_SECRETS = list(dict.fromkeys(filter(None, [
    STRIPE_TEST_WEBHOOK_SECRET,
    STRIPE_LIVE_WEBHOOK_SECRET,
    os.getenv("STRIPE_WEBHOOK_SECRET", ""),
])))
STRIPE_PUBLIC_BASE_URL = os.getenv("STRIPE_PUBLIC_BASE_URL", f"https://{PUBLIC_ROOT_HOST}").rstrip("/")
OPENAI_CONVERSIONS_API_KEY = os.getenv("OPENAI_CONVERSIONS_API_KEY", "")
COSMIC_TOOLS_INTEGRATION_SECRET = os.getenv(
    "COSMIC_TOOLS_INTEGRATION_SECRET", os.getenv("FORM_CALLBACK_SECRET", "")
)
FORM_CALLBACK_SECRET = COSMIC_TOOLS_INTEGRATION_SECRET
COSMIC_TOOLS_REGISTRATION_API_URL = os.getenv(
    "COSMIC_TOOLS_REGISTRATION_API_URL",
    "https://tools.cosmic135.com/integrations/registration-links/",
)
TOKEN_ENCRYPTION_KEY = os.getenv("TOKEN_ENCRYPTION_KEY", "")

SESSION_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SECURE = not DEBUG
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_SSL_REDIRECT = not DEBUG
SECURE_HSTS_SECONDS = 31536000 if not DEBUG else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG
SECURE_HSTS_PRELOAD = not DEBUG


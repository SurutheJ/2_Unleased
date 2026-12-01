"""
Base settings for the unleased_project project.

Holds everything that is IDENTICAL across every environment (installed
apps, middleware, templates, database engine, etc.). Anything that
differs between local development and production — DEBUG, ALLOWED_HOSTS,
security headers — lives in dev.py / prod.py instead, which both import
* from this file.

Secrets (SECRET_KEY, API keys) are never hardcoded here. They're read
from environment variables, which are loaded from a local .env file via
python-dotenv. See .env.example for the full list of variables a
teammate needs to set.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

# unleased_project/settings/base.py -> settings/ -> unleased_project/ -> project root
BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Load variables from a .env file in the project root (if present).
# In production, real environment variables (set by the host) take
# precedence over anything in .env — load_dotenv() never overrides a
# variable that's already set in the environment.
load_dotenv(BASE_DIR / '.env')


def get_env(name, default=None, required=False):
    """Small helper so a missing required secret fails loudly and early,
    instead of Django crashing later with a confusing error."""
    value = os.environ.get(name, default)
    if required and not value:
        raise RuntimeError(
            f"Required environment variable '{name}' is not set. "
            f"Copy .env.example to .env and fill it in."
        )
    return value


# ---- Secrets (from environment / .env — never hardcoded) ----
SECRET_KEY = get_env('SECRET_KEY', required=True)

# Example of a third-party API key read the same way. Add real ones here
# as the project grows — never commit the actual value, only the
# placeholder in .env.example.
MAPS_API_KEY = get_env('MAPS_API_KEY', default='')

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.sites',          # required by django-allauth
    # Authentication (A5): username/password login + Google OAuth
    'allauth',
    'allauth.account',
    'allauth.socialaccount',
    'allauth.socialaccount.providers.google',
    # Unleased apps
    'accounts',
    'listings',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'allauth.account.middleware.AccountMiddleware',
]

ROOT_URLCONF = 'unleased_project.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'unleased_project.wsgi.application'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'America/Chicago'
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
# Project-level static source (CSS/JS/images we author) vs. STATIC_ROOT
# below, which is only the `collectstatic` output for deployment.
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'

# User uploads (listing photos and videos). Stored on disk under media/,
# which is gitignored. In development runserver serves them (see urls.py);
# on PythonAnywhere add a static-files mapping /media/ -> <project>/media.
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

# Listing media limits (A9). Kept small because the free PythonAnywhere
# account has 512 MB of disk in total.
LISTING_MAX_PHOTOS = 6
LISTING_MAX_PHOTO_MB = 5
LISTING_MAX_VIDEOS = 1
LISTING_MAX_VIDEO_MB = 20
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Point Django to our custom user model
AUTH_USER_MODEL = 'accounts.UnleasedUser'


# ---------------------------------------------------------------------------
# Authentication (A5) - django-allauth
# ---------------------------------------------------------------------------
AUTHENTICATION_BACKENDS = [
    # Username/password login (also used by the /admin/ login)
    'django.contrib.auth.backends.ModelBackend',
    # allauth: lets users log in with username OR email, and (Part 2) Google
    'allauth.account.auth_backends.AuthenticationBackend',
]

SITE_ID = 1  # django.contrib.sites, needed by allauth

# Where @login_required / LoginRequiredMixin send logged-out users,
# and where users land after logging in or out.
LOGIN_URL = 'account_login'
LOGIN_REDIRECT_URL = 'home'
LOGOUT_REDIRECT_URL = 'home'
ACCOUNT_LOGOUT_REDIRECT_URL = 'home'

ACCOUNT_LOGIN_METHODS = {'username', 'email'}     # log in with either one
ACCOUNT_SIGNUP_FIELDS = ['email*', 'username*', 'password1*', 'password2*']
ACCOUNT_UNIQUE_EMAIL = True
ACCOUNT_EMAIL_VERIFICATION = 'none'   # no email server yet; .edu check is in accounts/signals.py
ACCOUNT_LOGOUT_ON_GET = False         # logging out needs a POST (with CSRF), not just a link
ACCOUNT_SESSION_REMEMBER = None       # show the "Remember me" checkbox

# No mail server: any email allauth would send (e.g. password reset) is
# printed to the console instead of failing.
EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'


# ---------------------------------------------------------------------------
# Google OAuth (A5 Part 2)
# ---------------------------------------------------------------------------
# The Google client ID/secret live in .env (locally) or the host's real
# environment / a .env file next to manage.py (PythonAnywhere) - never in the
# admin panel, never in git. Because the app is defined here in settings,
# do NOT also add a "Social application" for Google in /admin/ (allauth would
# then find two Google apps and raise MultipleObjectsReturned).
GOOGLE_CLIENT_ID = get_env('GOOGLE_CLIENT_ID', default='')
GOOGLE_CLIENT_SECRET = get_env('GOOGLE_CLIENT_SECRET', default='')
GOOGLE_LOGIN_ENABLED = bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET)

SOCIALACCOUNT_PROVIDERS = {
    'google': {
        'SCOPE': ['profile', 'email'],
        'AUTH_PARAMS': {'access_type': 'online'},
        # Only register the app when both values are present, so a machine
        # without Google keys still runs (the button is simply hidden).
        **({
            'APP': {
                'client_id': GOOGLE_CLIENT_ID,
                'secret': GOOGLE_CLIENT_SECRET,
                'key': '',
            },
        } if GOOGLE_LOGIN_ENABLED else {}),
    },
}

# Google has already verified the address, so an existing local account with
# the same email is signed in instead of failing with "email already in use".
SOCIALACCOUNT_EMAIL_AUTHENTICATION = True
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = True
SOCIALACCOUNT_AUTO_SIGNUP = True


# ---------------------------------------------------------------------------
# AI features (A6 Part 2)
# ---------------------------------------------------------------------------
# Local model: downloaded by transformers on first use (torch + transformers from requirements.txt).
# Default: ibm-granite/granite-4.0-micro, the model the Part 1 notebook chose (about 7 GB download).
# Qwen/Qwen2.5-1.5B-Instruct is a smaller, faster alternative (about 3 GB).
# Use a non-thinking model only: Qwen3 and SmolLM3 spend the whole token budget on <think> text.
LOCAL_LLM_MODEL = get_env('LOCAL_LLM_MODEL', default='ibm-granite/granite-4.0-micro')
# 'auto' = best single device (cuda, then mps, then cpu); or set 'cuda', 'mps' or 'cpu' explicitly.
LOCAL_LLM_DEVICE = get_env('LOCAL_LLM_DEVICE', default='auto')

# External API (Google Gemini, free tier). Key lives in .env, never in git.
GEMINI_API_KEY = get_env('GEMINI_API_KEY', default='')
# 'gemini-flash-latest' is Google's alias for the current Flash model. Pinned names get retired
# (gemini-2.5-flash returned 404 "no longer available to new users" for new keys).
GEMINI_MODEL = get_env('GEMINI_MODEL', default='gemini-flash-latest')
# Current Gemini models "think" before answering and bill that against the output budget.
# 'low' keeps it short; set GEMINI_THINKING_LEVEL= (empty) for models that reject it.
GEMINI_THINKING_LEVEL = get_env('GEMINI_THINKING_LEVEL', default='low')
GEMINI_MAX_OUTPUT_TOKENS = 1024
GEMINI_RETRIES = 2              # extra attempts after a 429/5xx (free tier is busy at times)
GEMINI_RETRY_DELAY = 1.5        # seconds; grows with each attempt

# Guardrail limits
AI_MAX_MESSAGE_CHARS = 2000      # longer messages are shortened before the model sees them
AI_MAX_NEW_TOKENS = 300          # hard cap on what the local model may generate
AI_COOLDOWN_SECONDS = 5          # minimum gap between two AI requests from one user
AI_EXTERNAL_TIMEOUT = 15         # seconds to wait for the Gemini API

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
FORM_RENDERER = 'core.form_renderer.ObjectTreeFormRenderer'

# Monthly editors contain multiple fields per work/resource row. Allow the
# supported formsets to submit together while keeping a finite parser limit.
DATA_UPLOAD_MAX_NUMBER_FIELDS = 25000

from dotenv import load_dotenv
from config.runtime import env_bool, get_secret_key

CONFIG_DIR = Path(os.environ.get('GPR_CONFIG_DIR', BASE_DIR)).resolve()
load_dotenv(CONFIG_DIR / '.env')
DEBUG = env_bool('DJANGO_DEBUG', True)
SECRET_KEY = get_secret_key(CONFIG_DIR, DEBUG)
ALLOWED_HOSTS = [host.strip() for host in os.environ.get(
    'DJANGO_ALLOWED_HOSTS', 'localhost,127.0.0.1' if DEBUG else ''
).split(',') if host.strip()]
if not DEBUG and (not ALLOWED_HOSTS or '*' in ALLOWED_HOSTS):
    from django.core.exceptions import ImproperlyConfigured
    raise ImproperlyConfigured('Укажите конкретные домены в DJANGO_ALLOWED_HOSTS.')

CSRF_TRUSTED_ORIGINS = [origin.strip() for origin in os.environ.get(
    'DJANGO_CSRF_TRUSTED_ORIGINS', ''
).split(',') if origin.strip()]
SECURE_SSL_REDIRECT = env_bool('DJANGO_SECURE_SSL_REDIRECT', not DEBUG)
SESSION_COOKIE_SECURE = env_bool('DJANGO_COOKIE_SECURE', not DEBUG)
CSRF_COOKIE_SECURE = env_bool('DJANGO_COOKIE_SECURE', not DEBUG)
SECURE_HSTS_SECONDS = 31536000 if not DEBUG else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = env_bool('DJANGO_HSTS_INCLUDE_SUBDOMAINS')
SECURE_HSTS_PRELOAD = env_bool('DJANGO_HSTS_PRELOAD')
if env_bool('DJANGO_TRUST_PROXY_SSL'):
    # Enable only behind a proxy that strips client-supplied forwarding headers.
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'core',
    'apps.accounts',
    'apps.projects',
    'apps.works',
    'apps.planning',
    'apps.rotation',
    'apps.personnel',
    'apps.estimates',
    'apps.production',
    'apps.resources',
    'apps.analytics',
    'apps.audit',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.middleware.gzip.GZipMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'apps.accounts.middleware.UserPresenceMiddleware',
    'core.impersonation.ActAsMiddleware',
    'core.middleware.CompanyAccessMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'core.context_processors.planning_tasks',
                'core.context_processors.staging_portal',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

from config.database import database_settings

DATABASES = {'default': database_settings(BASE_DIR)}
if DATABASES['default']['ENGINE']!='mssql' and (os.environ.get('MSSQL_HOST') or os.environ.get('MSSQL_NAME')):
    mssql_environment={**os.environ,'DJANGO_DB_ENGINE':'mssql'}
    DATABASES['mssql']=database_settings(BASE_DIR,mssql_environment)

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
]

AUTH_USER_MODEL = 'accounts.User'

LANGUAGE_CODE = 'ru-ru'
TIME_ZONE = 'Europe/Moscow'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static'] if (BASE_DIR / 'static').is_dir() else []
STATIC_ROOT = BASE_DIR / 'staticfiles'

MEDIA_URL = '/media/'
MEDIA_ROOT = Path(os.environ.get('DJANGO_MEDIA_ROOT', str(CONFIG_DIR / 'media')))
# Private files are served only by authenticated, object-scoped download views.
ACTUATION_FILES_ROOT = Path(os.environ.get('ACTUATION_FILES_ROOT', str(CONFIG_DIR / 'private_uploads' / 'actuation')))

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

LOGIN_REDIRECT_URL = '/dashboard/'
LOGOUT_REDIRECT_URL = '/accounts/login/'
LOGIN_URL = '/accounts/login/'

# Production navigation for administrators; no shared login ticket.
STAGING_PORTAL_URL = os.getenv('STAGING_PORTAL_URL', 'http://192.168.70.9:8002/').strip()
UAT_DATABASE = os.getenv('UAT_DATABASE', 'uat01_ivanov').strip()


# Corporate LDAP: service credentials are provided only by the server environment.
AUTHENTICATION_BACKENDS = ['apps.accounts.backends.DirectoryBackend', 'apps.accounts.backends.LocalBackend']
LDAP_ENABLED = env_bool('LDAP_ENABLED', False)
LDAP_SERVERS = [value.strip() for value in os.getenv('LDAP_SERVERS', '192.168.70.12,192.168.70.13').split(',') if value.strip()]
LDAP_PORT = int(os.getenv('LDAP_PORT', '389'))
LDAP_DOMAIN = os.getenv('LDAP_DOMAIN', 'yamalgazprom.local')
LDAP_BIND_USER = os.getenv('LDAP_BIND_USER', 'portal-ldap@yamalgazprom.local')
LDAP_BIND_PASSWORD = os.getenv('LDAP_BIND_PASSWORD', '')
LDAP_BASE_DN = os.getenv('LDAP_BASE_DN', 'OU=Yamaldorstroy,DC=yamalgazprom,DC=local')
LDAP_TIMEOUT = int(os.getenv('LDAP_TIMEOUT', '5'))

# Groups may live outside the OU used for user lookup.
LDAP_GROUP_BASE_DN = os.getenv("LDAP_GROUP_BASE_DN", "")

# Outgoing invitations. Server secrets stay outside the source tree; a company
# administrator can configure its own SMTP account in the portal instead.
PORTAL_PUBLIC_URL=os.getenv('PORTAL_PUBLIC_URL','http://192.168.70.9:8001/').rstrip('/')+'/'
EMAIL_BACKEND=os.getenv('EMAIL_BACKEND','django.core.mail.backends.smtp.EmailBackend')
EMAIL_HOST=os.getenv('EMAIL_HOST','')
EMAIL_PORT=int(os.getenv('EMAIL_PORT','587'))
EMAIL_HOST_USER=os.getenv('EMAIL_HOST_USER','')
EMAIL_HOST_PASSWORD=os.getenv('EMAIL_HOST_PASSWORD','')
DEFAULT_FROM_EMAIL=os.getenv('DEFAULT_FROM_EMAIL','site@yamaldorstroy.ru')
EMAIL_USE_TLS=env_bool('EMAIL_USE_TLS',True)
EMAIL_USE_SSL=env_bool('EMAIL_USE_SSL',False)
EMAIL_TIMEOUT=10
TRAINING_ROOT=Path(os.getenv('GPR_TRAINING_ROOT',str(CONFIG_DIR / '.runtime' / 'training')))
TRAINING_MODE=False

APPROVAL_EMAIL_ASYNC_ENABLED=env_bool('APPROVAL_EMAIL_ASYNC_ENABLED',True)
INVITATION_ASYNC_ENABLED=env_bool('INVITATION_ASYNC_ENABLED',True)

# Serve versioned vendor assets locally; precompress them during collectstatic.
STORAGES = {
    'default': {'BACKEND':'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND':'whitenoise.storage.CompressedStaticFilesStorage'},
}

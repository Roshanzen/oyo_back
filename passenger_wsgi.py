"""
cPanel / Phusion Passenger WSGI entrypoint for OyoPasal backend.

Point cPanel "Setup Python App" Application Startup File to: passenger_wsgi.py
and Application Entry Point to: application
"""
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
if str(BASE_DIR / 'apps') not in sys.path:
    sys.path.insert(0, str(BASE_DIR / 'apps'))

try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / '.env')
except ImportError:
    pass

from config import ensure_mysql_driver  # noqa: E402

ensure_mysql_driver()

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.production')

from django.core.wsgi import get_wsgi_application  # noqa: E402

application = get_wsgi_application()

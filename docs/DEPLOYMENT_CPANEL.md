# OyoPasal cPanel Shared Hosting & MySQL 8 Deployment Guide

## 1. Python App Setup (Phusion Passenger WSGI)
- **Application Root:** path containing `manage.py` (`backend/`).
- **Application Startup File:** `passenger_wsgi.py`
- **Application Entry Point:** `application`
- Install packages from `requirements.txt` inside the cPanel Python virtualenv (`PyMySQL`, `whitenoise`, `openpyxl`, `fpdf2` included for pure-Python execution without system C/Pango/Cairo packages). `config/__init__.py` automatically calls `pymysql.install_as_MySQLdb()` when `mysqlclient` is unavailable.

## 2. Production `.env` Variables
Configure in cPanel Environment Variables or `backend/.env`:
```env
DJANGO_SETTINGS_MODULE=config.settings.production
SECRET_KEY=<at-least-64-random-characters-not-containing-change>
ALLOWED_HOSTS=oyopasal.com,www.oyopasal.com,api.oyopasal.com
CSRF_TRUSTED_ORIGINS=https://oyopasal.com,https://www.oyopasal.com,https://api.oyopasal.com
CORS_ALLOWED_ORIGINS=https://oyopasal.com,https://www.oyopasal.com

DB_ENGINE=django.db.backends.mysql
DB_NAME=<cpanel_mysql_db_name>
DB_USER=<cpanel_mysql_db_user>
DB_PASSWORD=<strong_password>
DB_HOST=localhost
DB_PORT=3306

# cPanel shared hosting without Redis:
REDIS_URL=
CACHE_BACKEND=locmem
CELERY_TASK_ALWAYS_EAGER=True
NOTIFICATION_ASYNC_THREAD=False
```
*(Set `CACHE_BACKEND=db` and run `python manage.py createcachetable` if using multi-worker cache sharing without Redis.)*

## 3. Migrations & Static Files
Run inside cPanel SSH / Terminal after entering the Python virtualenv:
```bash
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py check --deploy
```

## 4. Cron Job (Replacing Celery Beat)
Schedule every 5 minutes in **cPanel -> Cron Jobs** to release abandoned checkout stock reservations:
```bash
*/5 * * * * cd /home/<user>/oyo_back && /home/<user>/virtualenv/oyo_back/3.12/bin/python manage.py release_expired_reservations >/dev/null 2>&1
```

## 5. Static, Media & Private Security (`.htaccess`)
Add a `.htaccess` rule in `public_html/` blocking direct access to sensitive paths and forwarding `/api/` + `/media/` + `/uploads/` to the Passenger app (or serving `backend/media` publicly EXCEPT `/media/protected_rider_docs/` and `/media/protected_delivery_proofs/`, which are stored outside `MEDIA_ROOT` in `PRIVATE_STORAGE_ROOT` and blocked with HTTP `403` by `config/urls.py`).

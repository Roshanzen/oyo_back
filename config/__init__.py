"""Config package initialization, MySQL driver fallback, and Celery app exposure."""


def ensure_mysql_driver():
    """Fallback cleanly to pure-Python PyMySQL when compiled mysqlclient (MySQLdb) is unavailable."""
    try:
        import MySQLdb  # noqa: F401
    except ImportError:
        try:
            import pymysql
            pymysql.install_as_MySQLdb()
        except ImportError:
            pass


ensure_mysql_driver()

from .celery import app as celery_app  # noqa: E402

__all__ = ('celery_app', 'ensure_mysql_driver')

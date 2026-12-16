"""WSGI entry point: gunicorn evmap.wsgi:app"""

from evmap import create_app

app = create_app()

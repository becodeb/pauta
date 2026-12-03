"""WSGI entry point: `gunicorn wsgi:app` (see gunicorn.conf.py)."""
from pauta.web import create_app

app = create_app()

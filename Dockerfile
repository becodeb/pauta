FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data PORT=8080

RUN useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin pauta \
 && mkdir -p /app /data && chown pauta /data

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY gunicorn.conf.py wsgi.py ./
COPY pauta ./pauta

USER pauta
VOLUME /data
# Coolify injects PORT (80); gunicorn.conf.py binds to it. A single worker keeps the scheduler thread unique.
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
  CMD python -c "import os,urllib.request as u; u.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT','8080'), timeout=3)" || exit 1
CMD ["gunicorn", "-c", "gunicorn.conf.py", "wsgi:app"]

FROM python:3.13-slim
# Unbuffered output so every log line shows up in `docker logs` immediately.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8000 \
    SPOOL_DIR=/data/spool
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Fixed UID so a bind-mounted queue directory can be chowned to it (chown 10001 <dir>).
RUN useradd -r -u 10001 app && mkdir -p /data/spool && chown -R app /data
COPY app.py gunicorn.conf.py ./
USER app
EXPOSE 8000
# Every 10 minutes; checks every 5s during the first 30s so the container is marked healthy quickly.
HEALTHCHECK --interval=600s --timeout=5s --start-period=30s --start-interval=5s \
    CMD python -c "import os, urllib.request as u; u.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT', '8000'), timeout=4)" || exit 1
CMD ["gunicorn", "-c", "gunicorn.conf.py", "app:app"]

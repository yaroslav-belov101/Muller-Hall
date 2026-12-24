FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

# tzdata provides the venue timezone independently of the host.
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 muller \
    && useradd --system --uid 10001 --gid 10001 --no-create-home muller \
    && install -d -m 0700 -o muller -g muller /data /data/state

COPY requirements.lock.txt ./
RUN python -m pip install --no-cache-dir -r requirements.lock.txt
COPY --chown=muller:muller manage.py ./
COPY --chown=muller:muller config ./config
COPY --chown=muller:muller operations ./operations
COPY --chown=muller:muller templates ./templates
COPY --chown=muller:muller static ./static
COPY --chown=muller:muller deploy/container_probe.py ./deploy/container_probe.py
COPY --chown=muller:muller deploy/container_jobs.sh ./deploy/container_jobs.sh
COPY --chown=muller:muller deploy/container_entrypoint.sh ./deploy/container_entrypoint.sh
RUN DJANGO_DEBUG=True python manage.py collectstatic --noinput \
    && chmod 0555 deploy/container_jobs.sh deploy/container_entrypoint.sh

USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["/app/deploy/container_entrypoint.sh"]
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "2", "--access-logfile", "/dev/null", "--error-logfile", "-"]

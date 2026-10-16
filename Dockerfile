FROM python:3.10-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.lock.txt requirements.deploy.txt ./
RUN pip install --no-cache-dir -r requirements.deploy.txt
COPY . .
RUN useradd --create-home --uid 10001 ai && mkdir -p /app/.local && chown ai:ai /app/.local
USER ai
EXPOSE 8010
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8010", "--workers", "2", "--timeout", "330", "--error-logfile", "-"]

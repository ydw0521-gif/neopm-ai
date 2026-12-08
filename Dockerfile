FROM python:3.10-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.lock.txt requirements.deploy.txt ./
COPY scripts/chat_gateway/requirements.txt scripts/chat_gateway/requirements.txt
RUN pip install --no-cache-dir -r requirements.deploy.txt
ARG WITH_DOCLING=true
COPY requirements.docling.txt ./
RUN if [ "$WITH_DOCLING" = "true" ]; then \
      apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 libgomp1 && \
      rm -rf /var/lib/apt/lists/* && \
      pip install --no-cache-dir torch==2.14.1+cpu torchvision==0.29.2+cpu \
        --index-url https://download.pytorch.org/whl/cpu && \
      pip install --no-cache-dir -r requirements.docling.txt; \
    fi
ARG DOCLING_DOWNLOAD_MODELS=false
RUN if [ "$DOCLING_DOWNLOAD_MODELS" = "true" ]; then \
      test "$WITH_DOCLING" = "true" && \
      docling-tools models download --output-dir /opt/docling/models; \
    fi
COPY . .
RUN useradd --create-home --uid 10001 ai && mkdir -p /app/.local && chown ai:ai /app/.local
USER ai
EXPOSE 8010
CMD ["gunicorn", "config.wsgi:application", "--config", "config/gunicorn.conf.py"]

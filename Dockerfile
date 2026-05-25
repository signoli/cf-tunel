FROM python:3.12-slim

# Evitar buffering de logs y .pyc
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencias del sistema mínimas
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    tzdata \
    && rm -rf /var/lib/apt/lists/*

# Instalar dependencias Python primero (cache de capas)
COPY requirements.txt .
RUN pip install -r requirements.txt

# Copiar código de la app
COPY app/ ./app/

# Crear directorio de datos
RUN mkdir -p /data

# Usuario no-root por seguridad
RUN useradd -m -u 1000 dashboard && \
    chown -R dashboard:dashboard /app /data
USER dashboard

# Healthcheck propio: la app expone /healthz
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://localhost:8080/healthz || exit 1

EXPOSE 8080

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]

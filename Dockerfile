# Demo pública del panel (Render u otra nube con Docker).
# Solo levanta `meli demo --publica`: Mercado Libre y Claude simulados, sin claves ni datos reales.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install . && rm -rf build && useradd --create-home --uid 10001 demo && chown demo /app
USER demo

# Render define PORT; localmente queda 8010
ENV PORT=8010
EXPOSE 8010
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/health')"
CMD ["sh", "-c", "exec meli demo --publica --host 0.0.0.0 --puerto ${PORT}"]

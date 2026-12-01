FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 YABOOKS_DATA_DIR=/data
WORKDIR /app
LABEL org.opencontainers.image.title="Nyxor BookFetch" org.opencontainers.image.description="Find. Download. Deliver."
COPY requirements-server.txt .
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir -r requirements-server.txt \
    && mkdir -p /data /storage && chown 568:568 /data /storage
COPY server/ /app/server/
USER 568:568
EXPOSE 8788
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 CMD ["python","-c","import urllib.request; urllib.request.urlopen('http://127.0.0.1:8788/api/v1/health',timeout=3).close()"]
CMD ["uvicorn","server.app:app","--host","0.0.0.0","--port","8788","--no-proxy-headers","--no-access-log"]

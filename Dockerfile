# CareHub – resident monitoring server (stdlib-only Python, tiny image)
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Kolkata

# tzdata so night/sleep windows use local time; paho-mqtt for MQTT rooms; cryptography for Web Push
RUN apt-get update && apt-get install -y --no-install-recommends tzdata curl \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir "paho-mqtt>=1.6,<3" "cryptography>=42" \
    && useradd -r -u 1000 -m carehub

WORKDIR /app
COPY carehub ./carehub
COPY web ./web
COPY tools ./tools
COPY run.py ./
# default config is copied into the volume on first start (see entrypoint)
COPY config/facility.json /app/defaults/facility.json
COPY docker/entrypoint.sh /entrypoint.sh
# explicit modes: host files may be owner-only (e.g. -rw------- on macOS), which the non-root user couldn't read
RUN chmod 755 /entrypoint.sh && mkdir -p /app/config /app/data && chmod -R a+rX /app && chown -R carehub /app

USER carehub
EXPOSE 8800/tcp 5600/udp
VOLUME ["/app/config", "/app/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8800/health >/dev/null || exit 1

ENTRYPOINT ["/entrypoint.sh"]

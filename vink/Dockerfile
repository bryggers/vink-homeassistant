ARG APP_IMAGE=ghcr.io/bryggers/vink:0.6.10
FROM ${APP_IMAGE} AS upstream
FROM ghcr.io/home-assistant/base:3.24

ARG BUILD_ARCH
ARG BUILD_VERSION=0.6.10

RUN apk add --no-cache icu-data-full nodejs-current postgresql18 postgresql18-client su-exec tzdata \
    && addgroup -S appdata && addgroup -g 1001 vink && adduser -D -u 1001 -G vink vink

WORKDIR /app
COPY --from=upstream /app/ /app/
COPY server.mjs ./
COPY rootfs/ /
RUN chmod 644 /app/server.mjs \
    && chmod 755 /etc /usr /usr/local /usr/local/bin /usr/local/bin/backup-* /usr/local/bin/database \
    /etc/s6-overlay/s6-rc.d/postgres/run /etc/s6-overlay/s6-rc.d/postgres/finish \
    /etc/s6-overlay/s6-rc.d/web/run /etc/s6-overlay/s6-rc.d/web/finish

EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10m --retries=3 \
    CMD curl -fsS -o /dev/null http://127.0.0.1:3000/gesundheit || exit 1

LABEL io.hass.name="Vink" \
      io.hass.description="Alarme aus Home Assistant und anderen Diensten ansehen und aufs Handy bekommen" \
      io.hass.arch="${BUILD_ARCH}" \
      io.hass.type="addon" \
      io.hass.version="${BUILD_VERSION}" \
      org.opencontainers.image.source="https://github.com/bryggers/vink-homeassistant" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later"

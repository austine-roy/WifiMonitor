# Firmware builder: PlatformIO + esptool in a container, so nothing needs installing on the host.
#   docker compose --profile firmware run --rm firmware esp32      # or esp32s3 / esp32c3
# Output: firmware/dist/carehub-node-<env>-full.bin  (flash at 0x0 on a new board)
#         firmware/dist/carehub-node-<env>-ota.bin   (upload on the node's "Firmware update" page)
FROM python:3.11-slim
RUN pip install --no-cache-dir "platformio>=6.1,<7" "esptool>=4.7,<5"
ENV PLATFORMIO_CORE_DIR=/root/.platformio
WORKDIR /fw
COPY build.sh /usr/local/bin/carehub-fw
RUN chmod +x /usr/local/bin/carehub-fw
ENTRYPOINT ["carehub-fw"]
CMD ["esp32"]

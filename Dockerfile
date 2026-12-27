# Preserve the currently deployed gateway runtime, without the HLS converter.
FROM ghcr.io/othienofelix21-max/strima-telegram-gateway:sha-5d2dd65fa1b8b95d6b2bbde4e1a26761ade4972c
COPY download_app.py /app/download_app.py

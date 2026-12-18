FROM ghcr.io/othienofelix21-max/strima-telegram-gateway:hls-download-aa615c24724ccad2f379badb4a79f4ce583cf34a
COPY download_app.py /app/download_app.py
COPY telegram_inventory.py /app/telegram_inventory.py

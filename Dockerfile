FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PORT=80

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .
COPY import_app.py .
COPY metadata_app.py .
COPY metadata_hotfix.py .
COPY archive_sync_app.py .
COPY copy_movies_app.py .
COPY register_existing_app.py .
COPY series_test_app.py .
COPY series_auto_app.py .
COPY series_strict_app.py .
COPY series_guarded_app.py .
COPY movie_strict_async_app.py .
COPY download_app.py .
COPY hls_download.py .

EXPOSE 80

CMD ["sh", "-c", "uvicorn download_app:app --host 0.0.0.0 --port ${PORT:-80} --workers 1"]
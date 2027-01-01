FROM python:3.12-slim
WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN python -m pip install --no-cache-dir fastapi==0.116.1 uvicorn==0.35.0 telethon==1.44.0 httpx==0.28.1 cryptography==46.0.7
COPY channel_gateway.py sign_in.py ./
USER 65532:65532
EXPOSE 8080
CMD ["uvicorn", "channel_gateway:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log", "--no-proxy-headers", "--timeout-graceful-shutdown", "120"]

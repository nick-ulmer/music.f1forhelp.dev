# =============================================================================
# music-server image
# =============================================================================
# Python app + ffmpeg (audio conversion) + Deno (the JavaScript runtime that
# current yt-dlp needs for full YouTube support).
# =============================================================================

# Stage 1: grab the Deno binary from the official "bin" image. This is the
# lightest way to get Deno without installing curl and running an install script.
FROM denoland/deno:bin AS deno

# Stage 2: the actual application image.
FROM python:3.12-slim

# ffmpeg does the audio extraction/conversion and thumbnail conversion.
# --no-install-recommends and cleaning apt lists keep the image small.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Put Deno on the PATH. yt-dlp enables Deno by default when it finds it.
COPY --from=deno /deno /usr/local/bin/deno

# Python settings: no .pyc files, unbuffered logs so `docker logs` is live.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv

# Install dependencies first so Docker can cache this layer: editing app code
# does not trigger a full reinstall.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Application code.
COPY app ./app

# Default locations inside the container (compose mounts volumes onto these).
ENV MUSIC_DIR=/data/music \
    DB_DIR=/data/db

EXPOSE 8000

# Lightweight health check using only the standard library (no curl needed).
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"

# --factory: uvicorn calls create_app() to build the app (see app/main.py).
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

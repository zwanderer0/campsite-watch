# Campsite Watch — single container for UGREEN NAS / Docker
# Python 3.12 + Chromium for the owner-operated verification panel
# Pinned by manifest-list digest (amd64 + arm64). The app imports
# datetime.UTC and requires Python >= 3.11; jammy ships 3.10 and must
# not be used. The guard below fails the build on any regression.
FROM mcr.microsoft.com/playwright/python:v1.49.1-noble@sha256:42e251ec3238672c931be6c3565ff279690ae072c3e22058128d0412494f6866

RUN python -c "import sys; assert sys.version_info >= (3, 11), f'Python {sys.version} too old: datetime.UTC needs 3.11+'"

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    API_HOST=0.0.0.0 \
    API_PORT=8765 \
    BROWSER_HEADLESS=true \
    MACOS_NOTIFY=false \
    TZ=America/Los_Angeles

# requirements.lock pins the exact proven production versions (generated
# from the running container); requirements.txt keeps the human-readable
# lower bounds for development.
COPY requirements.txt requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock \
    && playwright install --with-deps chromium \
    && apt-get update && apt-get install -y --no-install-recommends \
        xvfb x11vnc novnc websockify \
    && rm -rf /var/lib/apt/lists/*

COPY backend ./backend
COPY scripts ./scripts
COPY deploy/entrypoint.sh /usr/local/bin/entrypoint.sh
COPY frontend/dist ./frontend/dist
COPY requirements.txt README.md ./
RUN chmod +x /usr/local/bin/entrypoint.sh

# Persist DB, alerts, browser sessions outside the image. Browser storage
# contains account cookies and is tightened again by the app at runtime.
RUN install -d -m 700 /app/data/browser_sessions
VOLUME ["/app/data"]

EXPOSE 8765

HEALTHCHECK --interval=60s --timeout=10s --start-period=40s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/ping', timeout=5)"

# entrypoint.sh starts Xvfb (virtual display for the headed ReserveAmerica /
# native-Chrome flows on a headless NAS) then execs the API as PID 1.
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["python", "scripts/run_api.py"]

FROM python:3.12-slim

WORKDIR /app

# System libs for the stealth browsers (Scrapling/Patchright Chromium + Camoufox Firefox).
# The default store set needs no browser, but the fetch layer escalates to one
# when a store answers with a bot-wall, so they stay installed.
RUN apt-get update && apt-get install -y --no-install-recommends \
    wget gnupg ca-certificates curl \
    libasound2 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 \
    libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 \
    libgbm1 libpango-1.0-0 libcairo2 libgtk-3-0 libnss3 libnspr4 \
    libdbus-1-3 libexpat1 libx11-6 libxcb1 libxext6 libxi6 libxtst6 \
    fonts-liberation tzdata \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && (python -m scrapling install || true) \
 && (python -m camoufox fetch || camoufox fetch || true)

COPY . .

# The tracker database lives on a volume so redeploys keep the price history.
ENV HOST=0.0.0.0 PORT=8780 PYTHONUNBUFFERED=1 TRACKER_DATA_DIR=/data TZ=Asia/Dubai
VOLUME ["/data"]
EXPOSE 8780

HEALTHCHECK --interval=60s --timeout=5s --start-period=30s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8780/healthz || exit 1

CMD ["python3", "-m", "tracker.app"]

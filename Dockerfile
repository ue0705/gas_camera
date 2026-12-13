# 瓦斯表小幫手：LINE Bot + 每日排程 + 網頁儀表板

# ---------- 第一階段：安裝 Python 套件（uv 和下載快取不會進到最後的映像檔）----------
FROM python:3.12-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

# ---------- 第二階段：實際執行的映像檔 ----------
FROM python:3.12-slim

ENV TZ=Asia/Taipei \
    PYTHONUNBUFFERED=1 \
    GAS_CONFIG=/app/config/config.toml \
    PATH=/app/.venv/bin:$PATH

# ffmpeg：從攝影機截圖；tzdata：中午 12:00 要用台灣時間；curl：下載 cloudflared
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg tzdata ca-certificates curl libglib2.0-0 libgomp1 \
 && rm -rf /var/lib/apt/lists/*

# cloudflared：讓 LINE 連得進來的 Cloudflare 臨時通道（只往外連，NAS 不用開任何 port）
RUN arch="$(dpkg --print-architecture)" \
 && case "$arch" in amd64|arm64) cf="$arch" ;; armhf) cf=arm ;; *) echo "不支援的 CPU：$arch" && exit 1 ;; esac \
 && curl -fsSL -o /usr/local/bin/cloudflared \
      "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-$cf" \
 && chmod +x /usr/local/bin/cloudflared \
 && cloudflared --version

WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY gas_meter ./gas_meter
COPY config.toml /app/config.default.toml
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

# 建置時間（deploy.sh 會帶入，例如 2026-12-11 09:15），儀表板標題旁會顯示
ARG BUILD_TIME=""
ENV GAS_BUILD_TIME=$BUILD_TIME

EXPOSE 8788
HEALTHCHECK --interval=1m --timeout=10s --start-period=1m \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8788/api/settings', timeout=8)"

ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "-m", "gas_meter", "bot"]

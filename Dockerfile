# 瓦斯表小幫手：每日排程 + 網頁儀表板 + Discord 週報 + 欣泰帳單查詢 + 雙月瓦斯回報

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
    PATH=/app/.venv/bin:$PATH \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# ffmpeg：從攝影機截圖；tzdata：中午 12:00 要用台灣時間；libgomp1：ddddocr 的 onnxruntime 需要
# tesseract-ocr：整數度數的本地 OCR 交叉檢查（eng 語料，CPU，離線）
# Chromium 的系統套件由後面的 playwright install --with-deps 安裝（NAS 是 x86_64）
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg tzdata ca-certificates libglib2.0-0 libgomp1 tesseract-ocr \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY gas_meter ./gas_meter
COPY config.toml /app/config.default.toml
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh \
 && playwright install --with-deps --only-shell chromium \
 && rm -rf /var/lib/apt/lists/*

# 建置時間（deploy.sh 會帶入，例如 2026-12-11 09:15），儀表板標題旁會顯示
ARG BUILD_TIME=""
ENV GAS_BUILD_TIME=$BUILD_TIME

EXPOSE 8788
HEALTHCHECK --interval=1m --timeout=10s --start-period=1m \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8788/api/settings', timeout=8)"

ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "-m", "gas_meter", "run"]

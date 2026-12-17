# 2. 架構限制（Architecture Constraints）

## 2.1 技術限制

| 限制 | 說明 / 影響 |
|---|---|
| 攝影機：TP-Link Tapo C100 | 只提供 RTSP：`stream1`（1920x1080）、`stream2`（1280x720）。Wi-Fi 連線，偶爾逾時。夜間自動切紅外線黑白畫面 |
| 攝影機位置固定 | 數字格子的位置寫死在 `config.toml`；攝影機被移動就要重新量位置、重建樣本 |
| 瓦斯表外觀 | 整數：黑底白字，清楚；小數：暗紅底暗紅字、對比很低，第 3 位常在轉動 |
| 執行主機：QNAP TS-673A | x86_64（AMD Ryzen V1500B）、QTS、Container Station（Docker 27 + Compose v2）。Mac mini（ARM）只用來開發 |
| QNAP Docker 的 DNS | 容器預設 DNS 查不到外部網址 → compose 指定 `1.1.1.1`、`8.8.8.8` |
| 沒有固定對外 IP / 不開 port | LINE Webhook 需要公開 HTTPS → 用 Cloudflare 臨時通道（只往外連） |
| Python 3.12 + uv | 依賴：OpenCV（headless）、NumPy、Flask、line-bot-sdk、python-dotenv、Pillow |
| ffmpeg | 截圖用；Docker 映像檔用 apt 安裝 |

## 2.2 組織 / 費用限制

| 限制 | 說明 |
|---|---|
| 不花 AI token | 屋主明確不用 Claude / 雲端 OCR API → 本機影像處理（OpenCV 樣本比對 + 容器裡的 Tesseract） |
| LINE 免費方案 | 每月 200 則推播（push），用完不能加購、也不會扣款，只會發送失敗。回覆（reply）不計入。推播給群組時每個成員各算一則 |
| 不用 macOS 專屬功能 | 正式環境是 Linux 容器，不能用 Apple Vision OCR |

## 2.3 慣例

- 介面文字、紀錄、註解都用繁體中文（使用者看得懂）。
- 所有時間用台灣時間（`TZ=Asia/Taipei`），資料庫存本地時間 ISO 字串。
- 版本號同時寫在 `pyproject.toml` 和 `gas_meter/__init__.py`；建置時間由 `deploy.sh` 帶入。
- 機密只放 `.env`（不進版控、不進映像檔）。

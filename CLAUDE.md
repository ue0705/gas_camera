# CLAUDE.md

瓦斯小幫手：Tapo C100 攝影機讀瓦斯表度數（OpenCV 樣本比對，本機 Tesseract 交叉檢查，不用雲端 AI / OCR API）＋ 每小時排程 ＋ 網頁儀表板 ＋ Discord 週報 ＋ 欣泰帳單查詢 ＋ 雙月抄表網頁自動回報。
正式環境在 QNAP NAS 的 Docker（`ssh qnap-gas`），Mac 只用來開發。

- 開發、部署、維運的步驟與規則：`.claude/skills/gas-meter/SKILL.md`（動手前先讀）
- 架構（arc42）：`docs/arc42/README.md`
- 狀況處理：`docs/runbook.md`

最重要的幾條：

- 容器啟動命令是 `python -m gas_meter run`（舊版叫 `bot`，已刪）。
- 自動回報度數在雙月回報日（預設 28 日）、`[gasline] time`（預設 12:00）過後觸發：`gasline.submit_and_notify` 用無頭瀏覽器登入 LINE，把最新確認的整數度數送到抄表網頁。需要 `.env` 的 `GASLINE_LINE_EMAIL` / `GASLINE_LINE_PASSWORD`，以及 NAS `config.toml` 的 `[gasline] url`。每期只送一次；當天失敗可再試幾次，自動回報的 Discord 失敗提醒一天一則。儀表板「立即回報瓦斯度數」和命令列真的送出也走同一條，手動每次都發 Discord。試跑不發。沒設帳密就閒置。不要再接回舊的欣泰自報頁。連續讀失敗才發一則 Discord，不要每小時提醒。
- `.env` 是機密：不要印出、不要 commit。
- 部署用 `./deploy.sh`；NAS 的 `config/config.toml`、`data/`、`templates/`、`.env` 不會被覆蓋，新增設定區段要手動合併。
- 用 `uv run python …`；使用者看到的文字用繁體中文。
- 改了功能要同步更新版本號（`pyproject.toml`、`gas_meter/__init__.py`）與 `docs/`。

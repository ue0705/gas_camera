# CLAUDE.md

瓦斯小幫手：Tapo C100 攝影機讀瓦斯表度數（OpenCV 樣本比對，本機 Tesseract 交叉檢查，不用雲端 AI / OCR API）＋ 每小時排程 ＋ 網頁儀表板 ＋ Discord 週報 ＋ 欣泰自報度數。
正式環境在 QNAP NAS 的 Docker（`ssh qnap-gas`），Mac 只用來開發。

- 開發、部署、維運的步驟與規則：`.claude/skills/gas-meter/SKILL.md`（動手前先讀）
- 架構（arc42）：`docs/arc42/README.md`
- 狀況處理：`docs/runbook.md`

最重要的幾條：

- 容器啟動命令是 `python -m gas_meter run`（舊版叫 `bot`，已刪）。
- 自動自報度數在雙月 20 日、參考時間（預設 12:00）過後的第一筆成功讀數觸發：`htgas.submit_reading`（需要 .env 的 `HTGAS_USER_PHONE`）。每期只送一次。連續讀失敗才發一則 Discord，不要每小時提醒。
- `.env` 是機密：不要印出、不要 commit。
- 部署用 `./deploy.sh`；NAS 的 `config/config.toml`、`data/`、`templates/`、`.env` 不會被覆蓋，新增設定區段要手動合併。
- 用 `uv run python …`；使用者看到的文字用繁體中文。
- 改了功能要同步更新版本號（`pyproject.toml`、`gas_meter/__init__.py`）與 `docs/`。

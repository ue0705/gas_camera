# CLAUDE.md

瓦斯小幫手：Tapo C100 攝影機讀瓦斯表度數（OpenCV 樣本比對，不用 AI / OCR API）＋ LINE Bot ＋ 每日排程 ＋ 網頁儀表板。
正式環境在 QNAP NAS 的 Docker（`ssh qnap-gas`），Mac 只用來開發。

- 開發、部署、維運的步驟與規則：`.claude/skills/gas-meter/SKILL.md`（動手前先讀）
- 架構（arc42）：`docs/arc42/README.md`
- 狀況處理：`docs/runbook.md`

最重要的幾條：

- 不要在 Mac 上跑 `python -m gas_meter bot`（NAS 在跑 LINE Bot）。
- `.env` 是機密：不要印出、不要 commit。
- 部署用 `./deploy.sh`；NAS 的 `config/config.toml`、`data/`、`templates/`、`.env` 不會被覆蓋，新增設定區段要手動合併。
- 用 `uv run python …`；使用者看到的文字用繁體中文。
- 改了功能要同步更新版本號（`pyproject.toml`、`gas_meter/__init__.py`）與 `docs/`。

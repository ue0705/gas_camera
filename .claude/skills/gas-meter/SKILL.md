---
name: gas-meter
description: 瓦斯小幫手專案（Tapo 攝影機讀瓦斯表 + LINE Bot + 儀表板，跑在 QNAP NAS 的 Docker）的開發、部署與維運步驟。在這個專案改程式、部署到 NAS、看執行紀錄、教數字樣本、調整辨識或合理性檢查、處理讀數「待確認 / 數字不確定 / 截圖失敗」、或更新 NAS 設定時使用。
---

# 瓦斯小幫手：開發與維運

架構細節在 `docs/arc42/`，狀況處理在 `docs/runbook.md`。這份是動手前要知道的重點。

## 環境

| | |
|---|---|
| 正式環境 | QNAP NAS `192.168.51.230`，Docker 容器 `gas-meter`，專案資料夾 `/share/Container/gas-meter` |
| SSH | `ssh qnap-gas`（port 2201、金鑰 `~/.ssh/qnap_gas`、使用者 admin）；非互動指令加 `-o BatchMode=yes` |
| NAS 的 docker | `/share/CACHEDEV12_DATA/.qpkg/container-station/bin/docker`（不在 PATH） |
| NAS 沒有 scp / sftp | 傳檔用 `ssh qnap-gas 'cat > 檔案' < 本機檔`，或 `tar | ssh` |
| 儀表板 / API | `http://192.168.51.230:8788`（`/api/data`、`/api/read-now`、`/api/logs?lines=N`、`/api/settings`） |
| 攝影機 | Tapo C100 `192.168.51.42`，RTSP 帳密在 `.env` 的 `RTSP_URL` |
| 開發機 | Mac mini（ARM），`uv run python …`（系統 python 沒有 tomllib） |

## 規則

1. **不要在 Mac 上跑 `python -m gas_meter bot`**：NAS 正在跑 LINE Bot，同一個 Channel 只能有一個 Webhook。測儀表板用 `bot --no-line`，或寫小腳本呼叫 `create_dashboard(cfg).run(port=8799)`（data_dir 指向暫存資料夾的副本）。
2. **不要印出或 commit `.env`**；紀錄裡的 RTSP 帳密要用 `capture.mask_credentials()` 遮掉。
3. **不要短時間內連續部署**：Cloudflare 臨時通道會 429，LINE 可能斷線好幾分鐘。
4. **repo 是 public**：真實地址只放在 NAS 的 `config/config.toml`，專案的 `config.toml` 保持 `<地址>`；圖片要遮地址、打掉表號，不要 commit `.env`、`data/`、帳單或郵件內容。
5. **NAS 的 `config/config.toml` 不會被 deploy 覆蓋**。新增 `config.toml` 區段時，要把 NAS 設定拿下來合併、用 `tomllib` 驗證、備份成 `config.toml.bak` 再傳回去（步驟見 runbook「新增設定區段」）。保留 NAS 上使用者改過的值（例如 `[report]`）。
6. **教樣本前先親眼確認數字**（看 `/cells/<名>.png` 或截圖），教錯會讓辨識變差。
7. 測試寫入資料庫時，用 `dataclasses.replace(cfg, data_dir=<暫存>, templates_dir=<暫存>)` 指到副本，不要動正式的 `data/`、`templates/`、`config.toml`。
8. 使用者看的文字（紀錄、LINE 訊息、網頁）用繁體中文。

## 改程式的流程

1. 改 `gas_meter/`。所有讀數都走 `reading.take_reading()`；狀態只有 `ok / pending / rejected / unknown_digit / capture_failed`。
2. 驗證：
   - 語法：`uv run python -m py_compile gas_meter/*.py`
   - 辨識：`uv run python -m gas_meter --image <截圖> --no-save`
   - 合理性檢查是純函式（`check.judge()` / `check.resolve()`），用假的 `Record` 跑情境
   - 網頁：本機起測試儀表板，用瀏覽器看（日間 / 夜色兩種都要看、手機寬度）
   - 只改 `dashboard.html` / `logs.html` 時不用重建容器：網頁每次請求都重讀檔案，用 `docker exec -i gas-meter sh -c 'cat > /app/gas_meter/<檔名>'` 換掉（NAS 專案資料夾的 `gas_meter/` 也要一起更新），避免 Cloudflare 429
3. 有功能變動：`pyproject.toml` 與 `gas_meter/__init__.py` 的版本一起加，`uv lock`。
4. 需要的話更新 NAS 設定（規則 4）。
5. `./deploy.sh`（會自動清掉 gas-meter 的舊 `<none>` 映像檔（用 compose 標籤過濾，不要用不帶 filter 的 `docker image prune`，NAS 上還有其他專案），再 `docker builder prune -f` 清建置快取；一般約 40 秒，完全從頭約 5 分鐘），然後確認：

   ```bash
   curl -s http://192.168.51.230:8788/api/data | python3 -c "import json,sys; d=json.load(sys.stdin); print(d['version'], d['build_time'], d['summary']['latest'])"
   curl -s "http://192.168.51.230:8788/api/logs?lines=20" | python3 -c "import json,sys; print('\n'.join(json.load(sys.stdin)['lines']))"
   ```

   紀錄要看到「✅ LINE 連得到這台電腦了」。需要時 `curl -s -X POST http://192.168.51.230:8788/api/read-now` 實際讀一次。
6. 更新 `docs/`（arc42 相關章節、runbook）與 `README.md`，commit 並 push。

## 常見工作

- **自動學的整數樣本**：`templates/<數字>/auto_<讀數時間>_p<位>.png`（`learn.py`、`[learn]`）；學錯就在儀表板把那筆標誤讀（會一起刪），或直接刪檔。
- **整數樣本**：`docker exec gas-meter python -m gas_meter label <4 位度數> --image /app/data/unknown/<檔名>.jpg`
- **小數樣本**：儀表板「小數辨識」卡片，或 `POST /api/decimal/teach {"id": <讀數 id>, "digits": "46"}`
- **手動確認讀數**：`POST /api/records/<id>/status {"status": "ok" | "rejected"}`
- **補帳單抄表度數**（當本期瓦斯費起點，先備份 gas.db）：`docker exec gas-meter python -m gas_meter add 2026-10-25 1514 --note "帳單度數"`
- **README 圖片**：`docs/images/`（攝影機圖要把表號打馬賽克、LINE 圖要遮地址）
- **把 NAS 的樣本同步回 Mac（再 commit）**：`ssh qnap-gas 'cd /share/Container/gas-meter && tar -cf - templates' | tar -xf -`
- **在 NAS 容器抓原始畫面除錯**：`docker exec gas-meter sh -c 'ffmpeg -rtsp_transport tcp -i "$RTSP_URL" -frames:v 1 /tmp/x.jpg'`，再用 `docker exec gas-meter cat /tmp/x.jpg > x.jpg` 拿回來

## 重要常數與位置

- 座標系：1280x720（`[meter]`、`[decimal]`）；小數從原始解析度切（stream1 = 倍率 1.5）。
- 整數門檻 `min_score 0.95 / min_margin 0.04`；小數 `0.85 / 0.05`。
- 合理性檢查 `[check]`：前 14 天每天上限 5 度；之後 p90 × 2.5，平日 / 週末分開；不足 24 小時以 24 小時計；`max_increase` 50 以上一定是誤讀。
- 定期回報：雙月 24 日，接在中午排程後；只有 `ok` 會報；每期只報一次（`reports` 表）。**只發 `[report] to`（抄表員的官方群組，儀表板下拉選）**，沒選就不發；儀表板「含立即」只發一對一好友。不要讓任何測試或按鈕發到抄表員群組。抄表員實際上是 LINE 官方帳號（拉不進群組），所以 `to` 設成使用者自己，回報附轉傳提示（`forward_hint`），使用者再手動轉傳。
- LINE：關鍵字用 reply（免費）；定期回報用 push（計入每月 200 則）。
- Discord：雙月抄表日回報也同步發（失敗會提醒，`on_report_day`）。週報：`weekly.py`、`[weekly]`，每週一中午排程後發（失敗也發並提醒），Webhook 在 `.env` 的 `DISCORD_WEBHOOK_URL`（機密，不要印出）；`notices` 表防重複；預覽 / 補發 `python -m gas_meter weekly [--send]`。儀表板「含立即」會截圖、「週報 / 月報（純 DB）」只讀資料庫（`/api/discord-report`）。
- 瓦斯費：`[billing]`（林口區 = 欣泰石油氣，11.46 元/m³ 自 2026-08-01、基本費 60 元/月、兩個月一期，已對照帳單）；`billing.py` 估算，計費期間 = 雙月 24 日抄表日之間。調價時改設定（儀表板可改），不要寫爬蟲。
- 欣泰帳單歷史：`htgas.py`、`[htgas]`。中午排程讀完後呼叫 `htgas.run_sync()`，用 `ddddocr`（本地 ONNX 模型）認驗證碼；一天一次、60 秒 rate limit；帳號 `.env` 的 `HTGAS_USER_NO`（9 碼）/ `HTGAS_USER_NAME`（戶名；是個資，不要印出）。資料存 `htgas_bills` 表，同步狀態存 `htgas_sync`，dashboard 顯示在「欣泰瓦斯帳單歷史」。手動測試：`uv run python -m gas_meter htgas`。網站結構改了（`__VIEWSTATE` 缺失、`MDSAPI code` 非 00000）再動 `htgas.py`，否則不要碰頻率。

---
name: gas-meter
description: 瓦斯小幫手專案（Tapo 攝影機讀瓦斯表 + Discord 週報 + 欣泰帳單查詢 + 雙月抄表網頁回報 + 儀表板，跑在 QNAP NAS 的 Docker）的開發、部署與維運步驟。在這個專案改程式、部署到 NAS、看執行紀錄、教數字樣本、調整辨識或合理性檢查、處理讀數「待確認 / 數字不確定 / 截圖失敗」、或更新 NAS 設定時使用。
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
| 儀表板 / API | `http://192.168.51.230:8788`（`/` 是外殼頁 + 左側選單、`/dashboard` 才是瓦斯儀表板本身；`/api/data` 含 `health`、`/api/read-now`、`/api/logs?lines=N`、`/api/settings`、`/api/htgas/sync`、`/api/gasline/report`、`/api/portal`）。風景太陽／月亮笑臉＝正常、哭臉＝有問題；移上去或點一下可看各項同步時間 |
| 攝影機 | Tapo C100 `192.168.51.42`，RTSP 帳密在 `.env` 的 `RTSP_URL` |
| 開發機 | Mac mini（ARM），`uv run python …`（系統 python 沒有 tomllib） |

## 規則

1. **容器啟動命令是 `python -m gas_meter run`**（舊版叫 `bot`，已刪；Mac 本地測試也用 `run`）。要暫時關儀表板就把 `[dashboard] enabled` 設成 false，不要靠命令列旗標。
2. **不要印出或 commit `.env`**；紀錄裡的 RTSP 帳密要用 `capture.mask_credentials()` 遮掉。
3. **repo 是 public**：真實地址只放在 NAS 的 `config/config.toml`，專案的 `config.toml` 保持空白；圖片要遮地址、打掉表號，不要 commit `.env`、`data/`、帳單或郵件內容。
4. **NAS 的 `config/config.toml` 不會被 deploy 覆蓋**。新增 `config.toml` 區段時，要把 NAS 設定拿下來合併、用 `tomllib` 驗證、備份成 `config.toml.bak` 再傳回去（步驟見 runbook「新增設定區段」）。
5. **自動回報走抄表網頁**：0.30.0 起雙月回報日用 Playwright 登入 LINE 後送度數（`[gasline]`、`.env` 的 `GASLINE_LINE_*`）。不要接回舊的欣泰自報頁。沒設帳密就閒置。
6. **教樣本前先親眼確認數字**（看 `/cells/<名>.png` 或截圖），教錯會讓辨識變差。
7. 測試寫入資料庫時，用 `dataclasses.replace(cfg, data_dir=<暫存>, templates_dir=<暫存>)` 指到副本，不要動正式的 `data/`、`templates/`、`config.toml`。
8. 使用者看的文字（紀錄、Discord 訊息、網頁）用繁體中文。

## 改程式的流程

1. 改 `gas_meter/`。所有讀數都走 `reading.take_reading()`；狀態有 `ok / pending / suspect / misaligned / rejected / unknown_digit / capture_failed`。`suspect` 是倒退或增加過快，不算用量。`misaligned` 是對齊參考對不上、整數也讀不出來，會重試，Discord 當天只提醒一次。`[ocr]` 開著時（0.24.2 起設定檔預設關），整數在樣本比對之後會跑本機 Tesseract（`ocr.py`）。兩邊一致，或 OCR 四位都讀到且補上模板的 `?`，會寫進讀數備註。OCR 有 `?`，或四位沒有都達到 `veto_confidence`（預設 90），不否決模板，只在有差異時寫備註。四位信心都夠又不同才整筆 `unknown_digit`。小數 OCR 預設關。OCR 補上的位數不要自動學成樣本。
2. 驗證：
   - 語法：`uv run python -m py_compile gas_meter/*.py`
   - 辨識：`uv run python -m gas_meter --image <截圖> --no-save`
   - 合理性檢查是純函式（`check.judge()` / `check.resolve()`），用假的 `Record` 跑情境
   - 網頁：本機起測試儀表板，用瀏覽器看（日間 / 夜色兩種都要看、手機寬度）
   - 只改 `dashboard.html` / `logs.html` / `portal.html` 時不用重建容器：網頁每次請求都重讀檔案，用 `docker exec -i gas-meter sh -c 'cat > /app/gas_meter/<檔名>'` 換掉（NAS 專案資料夾的 `gas_meter/` 也要一起更新）
3. 有功能變動：`pyproject.toml` 與 `gas_meter/__init__.py` 的版本一起加，`uv lock`。
4. 需要的話更新 NAS 設定（規則 4）。
5. `./deploy.sh`（建置失敗會重試最多 3 次；確認 `/api/data` 的 version 與本機相同後才印「已更新」。成功後會自動清掉 gas-meter 的舊 `<none>` 映像檔（用 compose 標籤過濾，不要用不帶 filter 的 `docker image prune`，NAS 上還有其他專案），再 `docker builder prune -f` 清建置快取；一般約 40 秒，首次或改了 Dockerfile 前段約 5 分鐘），然後確認：

   ```bash
   curl -s http://192.168.51.230:8788/api/data | python3 -c "import json,sys; d=json.load(sys.stdin); print(d['version'], d['build_time'], d['summary']['latest'])"
   curl -s "http://192.168.51.230:8788/api/logs?lines=20" | python3 -c "import json,sys; print('\n'.join(json.load(sys.stdin)['lines']))"
   ```

6. 更新 `docs/`（arc42 相關章節、runbook）與 `README.md`，commit 並 push。

## 常見工作

- **自動學的整數樣本**：`templates/<數字>/auto_<讀數時間>_p<位>.png`（`learn.py`、`[learn]`）；學錯就在儀表板把那筆標誤讀（會一起刪），或直接刪檔。
- **整數樣本**：`docker exec gas-meter python -m gas_meter label <4 位度數> --image /app/data/unknown/<檔名>.jpg`
- **對齊參考**（攝影機移動、轉角度）：格子還對得上時執行 `python -m gas_meter set-align-ref`（或 `--image` 一張當時的 1280×720 成功截圖）。參考圖在 `templates/align_ref.png`，部署不會覆蓋。`margin` 建議涵蓋外框。試對齊不寫資料庫：`python -m gas_meter test-align`。單應不受 `max_shift_px` 限制；模板後備在 NAS 上若仍是 40，大位移要把它改成 0。
- **小數樣本**：儀表板「小數辨識」卡片，或 `POST /api/decimal/teach {"id": <讀數 id>, "digits": "46"}`
- **手動確認讀數**：`POST /api/records/<id>/status {"status": "ok" | "rejected"}`
- **補帳單抄表度數**（當本期瓦斯費起點，先備份 gas.db）：`docker exec gas-meter python -m gas_meter add 2026-10-25 1514 --note "帳單度數"`
- **README 圖片**：`docs/images/`（攝影機圖要把表號打馬賽克、圖裡的地址要遮掉）
- **把 NAS 的樣本同步回 Mac（再 commit）**：`ssh qnap-gas 'cd /share/Container/gas-meter && tar -cf - templates' | tar -xf -`
- **在 NAS 容器抓原始畫面除錯**：`docker exec gas-meter sh -c 'ffmpeg -rtsp_transport tcp -i "$RTSP_URL" -frames:v 1 /tmp/x.jpg'`，再用 `docker exec gas-meter cat /tmp/x.jpg > x.jpg` 拿回來

## 重要常數與位置

- 座標系：1280x720（`[meter]`、`[decimal]`）；小數從原始解析度切（stream1 = 倍率 1.5）。
- 截圖暖機：`[camera] warmup_frames` 預設 9（沒寫這個鍵也一樣）。同一條 ffmpeg 連線先丟掉前 9 張，再取 `frames` 張做中位數。NAS 舊設定不必先合併。設 0 就不丟。成功紀錄會寫「捨棄前 N 張」。
- 整數門檻 `min_score 0.85 / min_margin 0.02`；小數 `0.80 / 0.05`（0.24.2）。`[ocr]` 預設關。門檻只擋「真的不像」，讀錯靠合理性檢查把關，不要再把門檻調高或加 OCR 來補。
- 對齊：平常沿用 `data/align_state.json`。連續 3 次整數讀不出來才重跑自動對齊；新參數要數字窗健全、整數也和上一筆接得上才取代舊的。失敗次數寫在同一個檔，重啟不歸零。沿用失敗時同一張圖可改試固定位置，但不因此改寫參數。升級 0.32.0 後在容器內執行 `python -m gas_meter templates-fix --apply`，用已確認讀數重切樣本。離線評估：`python -m gas_meter eval --data <資料集>`。
- 合理性檢查 `[check]`：前 14 天每天上限 5 度；之後 p90 × 2.5，平日 / 週末分開。每天先收成最接近中午的一筆再算每日用量。不滿 24 小時照實際時數，另外至少留 1 度給煮飯洗澡，不把每個小時放大成一整天。`max_increase` 50 以上一定是誤讀。
- 抄表日：`[htgas.read_day]`，預設雙月 20 日。計費期間（`billing.period_bounds`）讀這個設定。
- Discord：`weekly.py`、`[weekly]`，每週一參考時間（預設 12:00）之後發一次；Webhook 在 `.env` 的 `DISCORD_WEBHOOK_URL`（機密）；`notices` 表防重複。連續讀數失敗另有一天一則的提醒（`failure_alert_after`）。儀表板「立即截圖傳到 Discord」會截圖再發；「週報 / 月報（純 DB）」只讀資料庫（`/api/discord-report`）。「立即回報瓦斯度數」才是送到抄表網頁。
- 瓦斯費：`[billing]`（林口區 = 欣泰石油氣，11.46 元/m³ 自 2026-08-01、基本費 100 元/月、兩個月一期，已對照帳單）；`billing.py` 估算，計費期間 = 雙月 20 日抄表日之間。`auto_price` 預設開：每天參考時間過後由 `gasprice.py` 看一次欣泰官網首頁，單價變了且生效日已到才更新。NAS 的 `config.toml` 不會被部署覆蓋，0.31.0 之後要把 `basic_fee_per_month` 手動改成 100。
- 瓦斯回報（`gasline.py`、`[gasline]`）：雙月預設 28 日、`time` 過後送最新確認整數，並上傳瓦斯表照片（`#file5`）。LINE 帳密在 `.env`。自動、儀表板手動、命令列真的送出都走 `submit_and_notify`，會發 Discord；試跑不發。試跑：`python -m gas_meter gasline-report --dry-run`。畫面存在 `data/gasline/`。第一次登入若要手機確認，Discord 會送驗證碼。
- 欣泰（`htgas.py`、`[htgas]`）：
  - 帳單歷史：`htgas.run_sync()`，參考時間過後呼叫，一天一次、60 秒 rate limit。`ddddocr` 認驗證碼（本地 ONNX 模型）。
  - 帳號：`.env` 的 `HTGAS_USER_NO`（9 碼）/ `HTGAS_USER_NAME`（戶名）；都是個資，不要印出。
  - 網站結構改了（`__VIEWSTATE` 缺失、`MDSAPI code` 非 00000）再動 `htgas.py`，否則不要碰頻率。

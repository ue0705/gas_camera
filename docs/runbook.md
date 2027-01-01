# 維運手冊（Runbook）

正式環境：QNAP NAS（192.168.51.230）上的 Docker 容器 `gas-meter`。
架構說明見 [arc42 文件](arc42/README.md)。

## 常用網址與指令

| 要做什麼 | 怎麼做 |
|---|---|
| 看儀表板 | http://192.168.51.230:8788 。風景右上太陽（夜色是月亮）笑臉表示讀表與每日同步正常，哭臉表示有問題；滑鼠移上去或手機點一下，會列出各項最後執行與成功時間 |
| 看執行紀錄（不用 SSH） | http://192.168.51.230:8788/logs |
| 下載所有讀數 | 儀表板「下載 CSV」 |
| 更新程式到 NAS | 在 Mac 專案資料夾執行 `./deploy.sh`（約 40 秒）。建置失敗會重試；確認儀表板版本與本機相同後才印「已更新」 |
| SSH 進 NAS | `ssh qnap-gas`（port 2201、金鑰 `~/.ssh/qnap_gas`） |
| NAS 上的 docker 指令 | `/share/CACHEDEV12_DATA/.qpkg/container-station/bin/docker` |
| 看容器狀態 | `ssh qnap-gas '/share/CACHEDEV12_DATA/.qpkg/container-station/bin/docker ps --filter name=gas-meter'` |
| 重啟容器 | `ssh qnap-gas 'cd /share/Container/gas-meter && PATH=/share/CACHEDEV12_DATA/.qpkg/container-station/bin:$PATH docker compose restart'` |

## 每小時會發生什麼

- 預設每小時整點讀一次存進資料庫（`[schedule] interval_min = 60`）。失敗每 5 分鐘重試，但只留在這個小時裡（截圖大約 35～60 秒，重試不會跨到下一筆）。`interval_min = 0` 才退回 `daily_times` 的每天固定時刻。
- 參考時間（`daily_times`，預設 12:00，取最接近中午的那個）過後才做下面幾件事，而且都不會因為每小時讀表而重複：
  - 查一次[欣泰石油氣帳單歷史](https://www.htgas.com.tw/officialweb/OFFICIALWEB/UserQueryQ.aspx)（`[htgas]`），一天一次。驗證碼用 `ddddocr`，失敗只是這天不更新。
  - 同一時間看一次[欣泰官網](https://www.htgas.com.tw/)首頁氣價（`[billing] auto_price`，預設開）。帳單沒設帳號或查詢失敗，仍會查氣價。氣價失敗不影響讀表、帳單、週報和自動回報。
  - 每週一發一次 Discord 週報（`[weekly]`）。那天已經有成功讀數時，不把後來某一個小時的失敗寫成整份週報失敗。
  - 雙月回報日（`[gasline]`，預設 28 日、`time` 預設 12:00）過後，把最新確認的整數度數送到抄表網頁。每期只成功一次；當天失敗最多試 `retries` 次（預設 3），自動回報的 Discord 失敗提醒一天一則。儀表板「立即回報瓦斯度數」和命令列真的送出也會發 Discord，手動每次都發。
- 連續 `failure_alert_after`（預設 3）個時段讀數失敗，才另發一則 Discord，同一天最多一則。
- 儀表板按鈕：「立即截圖傳到 Discord」會截圖再發；「立即回報瓦斯度數」把最新確認整數送到抄表網頁；「在 Discord 中週報 / 月報（純 DB）」只用資料庫整理，不截圖。
- 每日用量 = 當天最後一筆成功讀數 − 前一天最後一筆。一天只有舊的中午那筆時，數字和以前一樣。

## 處理狀況

### 儀表板太陽變成哭臉

- 滑鼠移到太陽或月亮上（手機點一下）會出現同步卡片：共幾項、每項最後執行與最後成功時間，有問題的附原因。
- `/api/data` 的 `health.ok` 為 false 時，`health.problems` 是問題清單；`health.items` 是每一項的名稱、狀態與時間。
- 剛部署、每日工作還沒跑過，或某項功能沒啟用，不會因此變成哭臉。氣價顯示「沿用舊價」仍算正常。
- 讀表：看最近一次讀取狀態與執行紀錄。每小時排程時，成功讀數超過約 3 小時會算過期。
- 帳單／氣價：看「欣泰瓦斯帳單歷史」與單價旁的核對時間；超過約 26 小時沒成功也會哭臉。

### 部署失敗，沒有印「已更新」

- `deploy.sh` 以前把 `docker compose … | tail -3` 的結束代碼當成成功，建置失敗仍會印「已更新」。現在會看 compose 真正的結束代碼。
- 若 NAS 連 Docker Hub 逾時（例如 `auth.docker.io` TLS handshake timeout），腳本會隔 15 秒重試，最多 3 次。只重跑 compose，不會重傳檔案，也不會覆蓋 NAS 的 `config/`、`data/`、`templates/`、`.env`。
- 三次都失敗會印「部署失敗，NAS 仍在跑舊版」，結束代碼非 0。這時舊容器還在跑，可以等網路恢復後再執行一次 `./deploy.sh`。
- 建置成功但 90 秒內 `/api/data` 的 `version` 沒對上本機，也會報錯、結束代碼非 0。先看容器有沒有起來，再用  
  `curl -s http://192.168.51.230:8788/api/data | python3 -c "import json,sys; print(json.load(sys.stdin)['version'])"`  
  核對版本。

### 瓦斯度數沒有自動回報

- 看儀表板「排程與通知」裡的瓦斯度數列：沒設網址或 LINE 帳密時會寫閒置原因，不會每小時報錯。
- NAS 升級到 0.30.0 之後要手動做兩件事（部署不會覆蓋這兩個檔）：
  1. 在 `/share/Container/gas-meter/.env` 加上 `GASLINE_LINE_EMAIL`、`GASLINE_LINE_PASSWORD`。
  2. 在 `/share/Container/gas-meter/config/config.toml` 加上 `[gasline]`（可從專案 `config.toml` 抄），並把 `url` 填成抄表網頁的完整網址。
- 第一次在 NAS 登入 LINE 時，手機 App 可能要確認一組驗證碼。Discord 會送出畫面上的數字，程式最多等 `verify_wait_sec`（預設 180 秒）。確認後登入狀態存在 `data/gasline/profile/`，之後通常不用再驗證。
- 試跑（登入、填表、截圖，不送出）：

  ```bash
  ssh qnap-gas 'PATH=/share/CACHEDEV12_DATA/.qpkg/container-station/bin:$PATH docker exec gas-meter python -m gas_meter gasline-report --dry-run'
  ```

  每一步的截圖和 HTML 在 NAS 的 `data/gasline/<時間>/`。試跑會填 `#gasnumber`、用 `#file5` 上傳瓦斯表照片，但不會按「確定送出」。成功時畫面應看得到表的照片，指令會印出 data URL 長度。
- 網站規定要附瓦斯表照片。程式優先用這筆讀數留下的圖，否則用 `data/latest.jpg`。上傳後若 `#H_inguid` 沒變成照片資料，會記成「照片上傳失敗」。
- 電話、地址空白，或縣市／行政區／路名還沒選好，不會送出。
- 網站若顯示期間未開，Discord 會單獨講，不當成帳密錯誤。
- 真的要立刻送：儀表板「立即回報瓦斯度數」，或拿掉 `--dry-run`。成功或失敗都會發 Discord（試跑不發）。手動送成功後，這一期的自動回報會略過。

### 欣泰帳單歷史沒更新

- 看儀表板「欣泰瓦斯帳單歷史」區塊的「上一次失敗」訊息，和日誌關鍵字 `欣泰`。
- 常見原因：
  - **沒設帳號**：`.env` 的 `HTGAS_USER_NO`（9 碼）或 `HTGAS_USER_NAME`（戶名）沒填，日誌會寫「沒設帳號⋯略過」。
  - **驗證碼試 5 次都沒過**：ddddocr 有時連續失手，不用管，隔天中午再試就會過。
  - **網站結構改了**：「查詢頁沒有 `__VIEWSTATE`」或「MDSAPI code=⋯」，要調整 `gas_meter/htgas.py`。
  - **用戶號碼或姓名有誤**：欣泰回 `Exists_Name_No=false`，檢查 `.env` 的值（姓名要全名，不是「姓◎◎」的遮罩版）。
- 手動測試（Mac 上直接跑，不經過 NAS）：`uv run python -m gas_meter htgas`，會印出 12 期帳單並寫入 `data/gas.db`。
- 線上手動更新：儀表板「欣泰瓦斯帳單歷史」區塊右上角的**「立即更新」**按鈕，走 `POST /api/htgas/sync`，和排程同一條路。
- 頻率是**一天一次**（參考時間過後觸發，不會每個小時都查），而且程式本身有 60 秒的 rate limit。不要為了除錯去改這個頻率，欣泰網站不想被機器頻繁打擾。

### 升級 0.32.0 之後（對齊與樣本）

部署不會覆蓋 NAS 的 `templates/`、`data/`。升級後在容器內重切樣本（先預覽再寫入）：

```bash
ssh qnap-gas '/share/CACHEDEV12_DATA/.qpkg/container-station/bin/docker exec gas-meter \
  python -m gas_meter templates-fix'
ssh qnap-gas '/share/CACHEDEV12_DATA/.qpkg/container-station/bin/docker exec gas-meter \
  python -m gas_meter templates-fix --apply'
```

之後讀表會把成功的對齊參數寫在 `data/align_state.json`（含位移、縮放、單應、連續失敗次數）。平常沿用這組參數；連續 3 次整數讀不出來才重跑自動對齊。讀數備註會寫「沿用對齊」或「重新對齊」。不要刪這個檔，除非要強迫下次重跑自動對齊。

### 出現「數字不確定」（整數有 `?`）

從 0.5.0 起大多會自動學（`[learn]`）：用上一次的度數推出這次是多少，把那格存成 `templates/<數字>/auto_*.png`，讀數備註會寫「自動學會 第 4 位=6」，截圖在 `data/learned/`。0～9 還沒學齊前每 2 小時（:30）多讀一次，來源顯示「學習用讀數」。

- 自動學錯了：儀表板把那筆讀數按「✕ 誤讀」，那次學的 `auto_` 樣本會一起刪掉。
- 還是 `?`、備註寫「可能是 1536、1537」：距離上次確認讀數太久分不出來，等下一次學習讀數，或照下面手動教。

1. 儀表板讀數紀錄 → 那一筆的「查看」看截圖，或直接看瓦斯表。
2. 截圖在 NAS 的 `data/unknown/<時間>.jpg`。在 NAS 容器裡建立樣本：

   ```bash
   ssh qnap-gas '/share/CACHEDEV12_DATA/.qpkg/container-station/bin/docker exec gas-meter \
     python -m gas_meter label 1534 --image /app/data/unknown/20261211_120000.jpg'
   ```

3. 「立即讀取一次」確認讀得到。

- 整數樣本是照「數字」存的，不分位數；個位數跑到還沒教過的數字（例如 1533→1534 時的 4）就會出現 `?`，教一次就好。
- 樣本最好白天、夜視各有一張：白天畫面跟夜視樣本比對只有 0.92 左右（0.24.2 起整數門檻是 0.85，這種情況不再變 `?`）。
- 2026-12-12 手動教了 1534（白天）；之後的新數字交給自動學。

0.26.2 起，整數有 `?` 會先用上一筆度數和這次的小數推，備註會寫「上一筆 …，整數推得 …」。推錯的話按「編輯」改正。

### 小數顯示 `?`（教小數）

0.27.1 起只比窗子裡面的字。攝影機角度改很多之後，先重做對齊參考，再教幾筆新角度的小數（0～9 都出現過一次最好）。最後一位剛好轉到一半時仍會是 `?`，這是正常的。

1. 儀表板「小數辨識」卡片會顯示最新截圖和最近一次的小數格放大圖。
2. 輸入看到的數字（例如 `46`，只看得清第一位就輸入 `4`），按「教它」。
3. 「已有樣本的數字」0～9 都亮起來之後就很少需要再教。白天和夜視畫面差很多，兩種都要教。
4. 教錯了：刪掉 NAS `templates/decimal/<數字>/` 裡那張 `<時間>_d<位>.png`。

### 出現「可疑」（度數倒退或增加太快）

- 意思：這筆本來會存成成功，但比上一筆成功讀數少超過 0.05（或整數變少），或增加快過 `[sanity] max_rate_per_hour`（預設每小時 2 度，再短也至少留 0.5 度）。
- 不算進每日用量。截圖留在 `data/suspect/`。同一天的 Discord 提醒最多一則。
- 處理：儀表板讀數紀錄按「編輯」，改正度數後存成成功，或標成誤讀、或刪掉。有留下整張截圖時，可以勾「用這筆修正來學習模板」。
- 一次把過去的成功讀數掃出來：儀表板「掃描倒退／暴增」，或
  `docker exec gas-meter python -m gas_meter scan-anomalies`（只列出）。確認後加 `--apply` 才會改成可疑。

### 連續讀取的小計怪怪的

- 「頭尾有幾筆讀不清楚」：小計是用寫出來的那幾筆算的，會少算頭尾那一兩分鐘。
- 「算不出小計」：讀到的不到兩筆，或前後對不起來。看那幾筆的放大圖，用「編輯」改正，小計會自動重算。
- 最小單位是 0.01 度，用量很少時誤差比例會比較大。

### 出現「待確認」

- 意思：讀到了，但比上次少、或增加量超過依過去用量算出的合理範圍。
- 通常不用管：之後的讀數接得上就會自動確認（或判定誤讀）。
- 想馬上處理：儀表板讀數紀錄那一筆按「✓ 正確」或「✕ 誤讀」（先看截圖）。
- 合理範圍的說明在「小數辨識」卡片最下面；參數在 `config.toml` 的 `[check]`。

### 截圖一直失敗

1. 執行紀錄頁看錯誤訊息（`Connection refused` / 逾時 / 401）。
2. Tapo App 確認攝影機在線、Wi-Fi 訊號；攝影機帳戶密碼有沒有改（改了要更新 NAS 的 `.env` 再重啟）。
3. 從 NAS 測試 port：`ssh qnap-gas 'nc -zv 192.168.51.42 554'`。
4. 「超過 N 秒沒有完成」通常是攝影機 Wi-Fi 不穩：`ssh qnap-gas 'ping -c 20 -q 192.168.51.42'`，正常應該 0% 掉包、幾 ms；2026-12-12 量到掉包 25%、平均 60 ms，8 張截圖要 35～50 秒。0.31.5 起每次還會先多抓 9 張暖機（通常不到 1 秒）。先把 NAS `config/config.toml` 的 `[camera] timeout_sec` 調大（已從 30 調成 60，要重啟容器才生效），根本解法是改善攝影機那邊的 Wi-Fi（靠近分享器 / 加中繼器）。

### Discord 週報沒收到

1. 執行紀錄找「Discord 週報」：啟動時會寫「每週一參考時刻之後發一次」或「沒有設定 DISCORD_WEBHOOK_URL」。
2. 「發送失敗：Discord 回應 HTTP 401 / 404」：Webhook 被刪掉或網址錯了，在 Discord 頻道設定 → 整合 → Webhook 重新複製，改 NAS 的 `.env` 後重啟容器（`docker compose up -d`）。
3. 補發這週的：儀表板按「在 Discord 中週報（純 DB）」，或 `docker exec gas-meter python -m gas_meter weekly --send`（先不加 `--send` 預覽）。

### 攝影機被移動過

1. 在 Mac：把 NAS 的 `data/latest.jpg` 拿下來，`uv run python -m gas_meter --image latest.jpg --debug`，看 `data/debug_cells.png` 紅框有沒有對準。
2. 調整 `[meter]` 的 `digit_centers_x` / `digit_top` / `digit_bottom`，以及 `[decimal]` 的 `centers_x` / `top` / `bottom`（都是 1280x720 座標）。
3. 改 NAS 的 `config/config.toml`，刪掉舊樣本（`templates/` 下的數字資料夾）重建。

### 瓦斯調價了 / 帳單金額對不上

1. 預設每天會看欣泰官網首頁「最新氣費價格」。單價變了且生效日已到，會自動改設定並發 Discord。儀表板單價旁會顯示「官網最後核對」時間；核對失敗則顯示「沿用舊價」。
2. 若關掉 `auto_price`，或官網格式改了自動更新失敗：儀表板「修改設定」→ 改「瓦斯每度單價」。開著自動更新時，下次核對仍會以官網為準。
3. 基本費應對照帳單：目前每月 100 元（每期 200 元）。`deploy.sh` 不會覆蓋 NAS 的 `config/config.toml`，從 0.31.0 升級後要手動把 `basic_fee_per_month` 改成 100。
4. 新一期帳單若和「度數 × 單價 + 每期基本費」差超過 5 元，Discord 會提醒一次。期間內若有調價，本來就會有差；這則只提醒，不會自動改設定。

### 補一筆帳單上的抄表度數

系統開始記錄前的那期，本期瓦斯費會從第一筆讀數起算。手上有帳單的抄表度數時，可以補進資料庫當起點：

```bash
ssh qnap-gas 'PATH=/share/CACHEDEV12_DATA/.qpkg/container-station/bin:$PATH docker exec gas-meter python -m gas_meter add 2026-10-25 1514 --note "10 月帳單抄表度數"'
```

- 補的讀數狀態是「成功」、來源是「手動輸入」；打錯了可以在儀表板把那筆「標成誤讀」。
- 先備份 `data/gas.db`（例如 `cp gas.db gas.db.bak-日期`）。
- 補的點跟第一筆自動讀數隔太久時，用量圖會從那點拉一條很陡的斜線。2026-12-11 補過 10/25 的 1514，因為這樣又刪掉了（備份在 `data/gas.db.bak-20261211-before-delete-manual`）。
- 要刪掉手動補的那筆（先備份）：

  ```bash
  ssh qnap-gas 'PATH=/share/CACHEDEV12_DATA/.qpkg/container-station/bin:$PATH docker exec gas-meter python -c "import sqlite3; c=sqlite3.connect(\"data/gas.db\"); print(c.execute(\"delete from readings where source=\x27manual\x27\").rowcount); c.commit()"'
  ```

- 之後每期抄表日（暫定雙月 20 日，欣泰沒公布確切日期）中午都有自動讀數，不用再手動補。

## 修改設定

- **從儀表板**：排程時間、瓦斯單價、基本費 → 「修改設定」，存檔立即生效（會寫回 NAS 的 `config/config.toml`，留 `.bak`）。
- **其他參數**（包括抄表日）：直接改 NAS 的 `/share/Container/gas-meter/config/config.toml`，再重啟容器。
- **機密**（攝影機帳密、Discord Webhook、`HTGAS_USER_NO` / `HTGAS_USER_NAME`、`GASLINE_LINE_EMAIL` / `GASLINE_LINE_PASSWORD`）：改 NAS 的 `/share/Container/gas-meter/.env`，再重啟容器。

### 新增設定區段

`deploy.sh` 不會覆蓋 NAS 的 `config/config.toml`。程式新增了 `config.toml` 區段（例如 0.3.0 的 `[decimal]`、`[check]`、`[camera] frames`，0.4.0 的 `[billing]`，0.13.0 的 `[schedule] interval_min` / `failure_alert_after` / `capture_budget_sec`，0.30.0 的 `[gasline]`，以及 2026-12-14 的格子座標）時：

0.31.0 的 `[billing] auto_price` 例外：沒寫這個鍵也當作 true，舊設定檔不必先合併。但 NAS 上的 `basic_fee_per_month` 仍是舊值 60 的話，要手動改成 100（只改這一個值即可）。

0.31.5 的 `[camera] warmup_frames` 例外：沒寫這個鍵也當作 9，舊設定檔不必先合併。要改成別的張數或關掉（0）再寫進 NAS 的設定。

0.18.0 的 `[ocr]` 例外：沒有這個區段也會用程式預設（整數交叉檢查開、小數關、單字信心 70、否決信心 90）。0.18.1 的 `veto_confidence` 沒寫也是 90。要改門檻再合併，不合併也能跑。

1. 把 NAS 的設定拿下來：`ssh qnap-gas 'cat /share/Container/gas-meter/config/config.toml' > /tmp/nas.toml`
2. 把專案 `config.toml` 的新區段合併進去（保留 NAS 上的 `[report]` 等既有設定），用 `tomllib` 確認能解析。
3. 傳回去並備份：`ssh qnap-gas 'cd /share/Container/gas-meter/config && cp config.toml config.toml.bak && cat > config.toml' < /tmp/nas.toml`
4. `./deploy.sh` 或重啟容器。

## 發新版本

1. 改程式，在 Mac 上用 `uv run python -m gas_meter --image <截圖>` 測試辨識。
2. 有功能變動就把 `pyproject.toml` 和 `gas_meter/__init__.py` 的版本一起加一，執行 `uv lock`。
3. 需要的話更新 NAS 設定（見上一節）。
4. `./deploy.sh`。腳本會先傳程式，再在 NAS 上 `docker compose up -d --build`。建置失敗會隔 15 秒重試，最多 3 次，只重跑 compose、不重傳檔案。三次都失敗會印「部署失敗，NAS 仍在跑舊版」，結束代碼非 0，不會清舊映像檔，也不會印「已更新」。
   建置成功後最多等 90 秒，確認 `http://192.168.51.230:8788/api/data` 的 `version` 和本機 `gas_meter/__init__.py` 相同，才印「已更新」和版本號。版本不同或逾時會報錯，結束代碼非 0。
   確認成功後會自動刪掉 gas-meter 的舊映像檔（`<none>`，每個約 900 MB，只清這個專案的），也會清掉建置快取（每次約 0.7～1.2 GB；NAS 上所有專案共用，清掉只會讓下次建置慢一點）。實測一般部署約 40 秒，完全從頭建置約 5 分鐘。
   只改 `dashboard.html` / `logs.html` 時可以不重建，見 SKILL.md。
5. 確認：儀表板標題顯示新版本與 build time、「立即讀取一次」成功。若 `deploy.sh` 已印「已更新」和版本號，代表 `/api/data` 的版本已經對上。
6. `git commit` 並 `git push`。

### NAS 空間：舊映像檔與建置快取

- 查看：`docker system df`（NAS 上的 docker 在 `/share/CACHEDEV12_DATA/.qpkg/container-station/bin/docker`）。
- 手動清 gas-meter 的舊映像檔：`docker image prune -f --filter label=com.docker.compose.project=gas-meter`（deploy.sh 在版本確認成功後才會做）。
- 建置快取（Build Cache）是 NAS 上所有專案共用的，清掉只會讓下次 build 變慢、不會掉資料。deploy.sh 在版本確認成功後才會 `docker builder prune -f`（使用者 2026-12-12 決定：這個專案不常部署，寧可慢一點也不留快取）。建置三次都失敗時不會清。

## 備份

- 重要資料都在 NAS 的 `/share/Container/gas-meter/`：`data/gas.db`、`templates/`、`config/`、`.env`。
- 建議用 QNAP 的 Hybrid Backup Sync 定期備份這個資料夾；或定期從儀表板下載 CSV。
- `templates/` 也有放在 git（從 NAS 同步回 Mac 後 commit）：`ssh qnap-gas 'cd /share/Container/gas-meter && tar -cf - templates' | tar -xf -`

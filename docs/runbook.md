# 維運手冊（Runbook）

正式環境：QNAP NAS（192.168.51.230）上的 Docker 容器 `gas-meter`。
架構說明見 [arc42 文件](arc42/README.md)。

## 常用網址與指令

| 要做什麼 | 怎麼做 |
|---|---|
| 看儀表板 | http://192.168.51.230:8788 |
| 看執行紀錄（不用 SSH） | http://192.168.51.230:8788/logs |
| 下載所有讀數 | 儀表板「下載 CSV」 |
| 更新程式到 NAS | 在 Mac 專案資料夾執行 `./deploy.sh`（約 40 秒） |
| SSH 進 NAS | `ssh qnap-gas`（port 2201、金鑰 `~/.ssh/qnap_gas`） |
| NAS 上的 docker 指令 | `/share/CACHEDEV12_DATA/.qpkg/container-station/bin/docker` |
| 看容器狀態 | `ssh qnap-gas '/share/CACHEDEV12_DATA/.qpkg/container-station/bin/docker ps --filter name=gas-meter'` |
| 重啟容器 | `ssh qnap-gas 'cd /share/Container/gas-meter && PATH=/share/CACHEDEV12_DATA/.qpkg/container-station/bin:$PATH docker compose restart'` |

## 每天會發生什麼

- 12:00 自動讀一次存進資料庫。失敗每 5 分鐘重試，最多 7 次。
- 中午讀完後順便查一次[欣泰石油氣帳單歷史](https://www.htgas.com.tw/officialweb/OFFICIALWEB/UserQueryQ.aspx)（`[htgas]`），儀表板顯示每期度數、金額、繳費狀態。驗證碼用 `ddddocr` 自動辨識，失敗會在 5 次內重試；全部失敗也只是這天不更新、不會中斷其他功能。
- **雙月 20 日**（2、4、6、8、10、12 月；`[htgas.submit]`）中午讀表成功後，自動把度數送到[欣泰自報度數網站](https://www.htgas.com.tw/officialweb/OFFICIALWEB/MntGrcs_UserInput_Q.aspx)，結果發到 Discord（成功：「✅ 已送出 X m³」；失敗：「❌ ...，請自己去欣泰網頁填寫度數 X m³」）。那天讀表失敗就不送，Discord 也會提醒。同一期只送一次（`htgas_submit` 表的 period 檢查）。
- 每週一中午那次讀完（含重試）後，把今天和前 7 天的摘要發到 Discord（`[weekly]`）。中午失敗也會發，開頭寫「⚠️ 本次截取資料失敗」。
- 儀表板按鈕：「立即截圖 + Discord 回報」會截圖再發；「在 Discord 中週報 / 月報（純 DB）」只用資料庫整理，不截圖。

## 處理狀況

### 欣泰帳單歷史沒更新

- 看儀表板「欣泰瓦斯帳單歷史」區塊的「上一次失敗」訊息，和日誌關鍵字 `欣泰`。
- 常見原因：
  - **沒設帳號**：`.env` 的 `HTGAS_USER_NO`（9 碼）或 `HTGAS_USER_NAME`（戶名）沒填，日誌會寫「沒設帳號⋯略過」。
  - **驗證碼試 5 次都沒過**：ddddocr 有時連續失手，不用管，隔天中午再試就會過。
  - **網站結構改了**：「查詢頁沒有 `__VIEWSTATE`」或「MDSAPI code=⋯」，要調整 `gas_meter/htgas.py`。
  - **用戶號碼或姓名有誤**：欣泰回 `Exists_Name_No=false`，檢查 `.env` 的值（姓名要全名，不是「姓◎◎」的遮罩版）。
- 手動測試（Mac 上直接跑，不經過 NAS）：`uv run python -m gas_meter htgas`，會印出 12 期帳單並寫入 `data/gas.db`。
- 線上手動更新：儀表板「欣泰瓦斯帳單歷史」區塊右上角的**「立即更新」**按鈕，走 `POST /api/htgas/sync`，和排程同一條路。
- 頻率是**一天一次**（中午讀表後觸發），而且程式本身有 60 秒的 rate limit。不要為了除錯去改這個頻率，欣泰網站不想被機器頻繁打擾。

### 欣泰自報度數沒送出 / 失敗

- 看 Discord 訊息和日誌關鍵字 `自報度數`。
- 常見原因：
  - **沒設電話**：`.env` 的 `HTGAS_USER_PHONE` 沒填。帳單查詢不受影響，但自動自報度數會略過；儀表板「欣泰瓦斯帳單歷史」卡片會顯示「尚未設 HTGAS_USER_PHONE」。
  - **地址比對失敗**：`.env` 設了 `HTGAS_USER_ADDR_CONTAINS`，但欣泰回的地址不含它。多半是用戶號碼寫錯或 `HTGAS_USER_ADDR_CONTAINS` 設得太嚴。到 NAS 的 `.env` 確認並重啟容器。
  - **已經送過了**：`htgas_submit` 表這一期（例如 2026-12）有成功紀錄，就不會重複送。手動補送：用儀表板按鈕（會另記為 period=''）或 `docker exec gas-meter python -m gas_meter submit <度數>`。
  - **讀表失敗**：那天中午讀取沒成功就不自動送（避免送錯度數），Discord 會提醒「請自己去 ... 填寫度數」。
- 線上手動測試：儀表板「欣泰瓦斯帳單歷史」卡片的**「立即上傳」**按鈕。按下去會先 dry-run（走完驗證碼和地址檢查，不會真的送），讓你看地址正確後再按確認才真送。
- 命令列 dry-run（Mac 本機）：`uv run python -m gas_meter submit 1533 --dry-run`
- 自動自報度數的頻率是**一期一次**（雙月 20 日中午一次，當天失敗就隔期）；程式本身有 30 秒的 rate limit。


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
- 樣本最好白天、夜視各有一張：白天畫面跟夜視樣本比對只有 0.92 左右，低於門檻 0.95 也會變 `?`。
- 2026-12-12 手動教了 1534（白天）；之後的新數字交給自動學。

### 小數顯示 `?`（教小數）

1. 儀表板「小數辨識」卡片會顯示最近一次的小數格放大圖。
2. 輸入看到的數字（例如 `46`，只看得清第一位就輸入 `4`），按「教它」。
3. 「已有樣本的數字」0～9 都亮起來之後就很少需要再教。白天和夜視畫面差很多，兩種都要教。
4. 教錯了：刪掉 NAS `templates/decimal/<數字>/` 裡那張 `<時間>_d<位>.png`。

### 出現「待確認」

- 意思：讀到了，但比上次少、或增加量超過依過去用量算出的合理範圍。
- 通常不用管：之後的讀數接得上就會自動確認（或判定誤讀）。
- 想馬上處理：儀表板讀數紀錄那一筆按「✓ 正確」或「✕ 誤讀」（先看截圖）。
- 合理範圍的說明在「小數辨識」卡片最下面；參數在 `config.toml` 的 `[check]`。

### 截圖一直失敗

1. 執行紀錄頁看錯誤訊息（`Connection refused` / 逾時 / 401）。
2. Tapo App 確認攝影機在線、Wi-Fi 訊號；攝影機帳戶密碼有沒有改（改了要更新 NAS 的 `.env` 再重啟）。
3. 從 NAS 測試 port：`ssh qnap-gas 'nc -zv 192.168.51.42 554'`。
4. 「超過 N 秒沒有完成」通常是攝影機 Wi-Fi 不穩：`ssh qnap-gas 'ping -c 20 -q 192.168.51.42'`，正常應該 0% 掉包、幾 ms；2026-12-12 量到掉包 25%、平均 60 ms，8 張截圖要 35～50 秒。先把 NAS `config/config.toml` 的 `[camera] timeout_sec` 調大（已從 30 調成 60，要重啟容器才生效），根本解法是改善攝影機那邊的 Wi-Fi（靠近分享器 / 加中繼器）。

### Discord 週報沒收到

1. 執行紀錄找「Discord 週報」：啟動時會寫「每週一中午排程讀完後發」或「沒有設定 DISCORD_WEBHOOK_URL」。
2. 「發送失敗：Discord 回應 HTTP 401 / 404」：Webhook 被刪掉或網址錯了，在 Discord 頻道設定 → 整合 → Webhook 重新複製，改 NAS 的 `.env` 後重啟容器（`docker compose up -d`）。
3. 補發這週的：儀表板按「在 Discord 中週報（純 DB）」，或 `docker exec gas-meter python -m gas_meter weekly --send`（先不加 `--send` 預覽）。

### 攝影機被移動過

1. 在 Mac：把 NAS 的 `data/latest.jpg` 拿下來，`uv run python -m gas_meter --image latest.jpg --debug`，看 `data/debug_cells.png` 紅框有沒有對準。
2. 調整 `[meter]` 的 `digit_centers_x` / `digit_top` / `digit_bottom`，以及 `[decimal]` 的 `centers_x` / `top` / `bottom`（都是 1280x720 座標）。
3. 改 NAS 的 `config/config.toml`，刪掉舊樣本（`templates/` 下的數字資料夾）重建。

### 瓦斯調價了 / 帳單金額對不上

1. 看欣泰官網首頁「最新氣費價格」（儀表板瓦斯費卡片有連結）。
2. 儀表板「修改設定」→ 改「瓦斯每度單價」；基本費對照帳單上的基本費（每月金額 = 帳單基本費 ÷ 2）。
3. 存檔立即生效，單價生效日自動設為今天。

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

- 之後每期抄表日（雙月 24 日）中午都有自動讀數，不用再手動補。

## 修改設定

- **從儀表板**：排程時間、瓦斯單價、基本費 → 「修改設定」，存檔立即生效（會寫回 NAS 的 `config/config.toml`，留 `.bak`）。
- **其他參數**（包括自報度數的月份/日期）：直接改 NAS 的 `/share/Container/gas-meter/config/config.toml`，再重啟容器。
- **機密**（攝影機帳密、Discord Webhook、`HTGAS_USER_NO` / `HTGAS_USER_NAME` / `HTGAS_USER_PHONE` / `HTGAS_USER_ADDR_CONTAINS`）：改 NAS 的 `/share/Container/gas-meter/.env`，再重啟容器。

### 新增設定區段

`deploy.sh` 不會覆蓋 NAS 的 `config/config.toml`。程式新增了 `config.toml` 區段（例如 0.3.0 的 `[decimal]`、`[check]`、`[camera] frames`，0.4.0 的 `[billing]`）時：

1. 把 NAS 的設定拿下來：`ssh qnap-gas 'cat /share/Container/gas-meter/config/config.toml' > /tmp/nas.toml`
2. 把專案 `config.toml` 的新區段合併進去（保留 NAS 上的 `[report]` 等既有設定），用 `tomllib` 確認能解析。
3. 傳回去並備份：`ssh qnap-gas 'cd /share/Container/gas-meter/config && cp config.toml config.toml.bak && cat > config.toml' < /tmp/nas.toml`
4. `./deploy.sh` 或重啟容器。

## 發新版本

1. 改程式，在 Mac 上用 `uv run python -m gas_meter --image <截圖>` 測試辨識。自報度數：`uv run python -m gas_meter submit <度數> --dry-run`。
2. 有功能變動就把 `pyproject.toml` 和 `gas_meter/__init__.py` 的版本一起加一，執行 `uv lock`。
3. 需要的話更新 NAS 設定（見上一節）。
4. `./deploy.sh`；儀表板標題旁會顯示新版本與建置時間。部署完會自動刪掉 gas-meter 的舊映像檔（`<none>`，每個約 900 MB，只清這個專案的），也會清掉建置快取（每次約 0.7～1.2 GB；NAS 上所有專案共用，清掉只會讓下次建置慢一點）。實測一般部署約 40 秒，完全從頭建置約 5 分鐘。
   只改 `dashboard.html` / `logs.html` 時可以不重建，見 SKILL.md。
5. 確認：儀表板標題顯示新版本與 build time、「立即讀取一次」成功。
6. `git commit` 並 `git push`。

### NAS 空間：舊映像檔與建置快取

- 查看：`docker system df`（NAS 上的 docker 在 `/share/CACHEDEV12_DATA/.qpkg/container-station/bin/docker`）。
- 手動清 gas-meter 的舊映像檔：`docker image prune -f --filter label=com.docker.compose.project=gas-meter`（deploy.sh 每次都會做）。
- 建置快取（Build Cache）是 NAS 上所有專案共用的，清掉只會讓下次 build 變慢、不會掉資料。deploy.sh 每次部署完都會 `docker builder prune -f`（使用者 2026-12-12 決定：這個專案不常部署，寧可慢一點也不留快取）。

## 備份

- 重要資料都在 NAS 的 `/share/Container/gas-meter/`：`data/gas.db`、`templates/`、`config/`、`.env`。
- 建議用 QNAP 的 Hybrid Backup Sync 定期備份這個資料夾；或定期從儀表板下載 CSV。
- `templates/` 也有放在 git（從 NAS 同步回 Mac 後 commit）：`ssh qnap-gas 'cd /share/Container/gas-meter && tar -cf - templates' | tar -xf -`

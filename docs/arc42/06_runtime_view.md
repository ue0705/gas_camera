# 6. 執行期視圖（Runtime View）

## 6.1 在 LINE 輸入「報瓦斯」

```mermaid
sequenceDiagram
    actor U as 使用者
    participant L as LINE
    participant CF as Cloudflare 通道
    participant B as GasBot（:8765）
    participant R as take_reading
    participant C as 攝影機

    U->>L: 報瓦斯
    L->>CF: Webhook POST /callback
    CF->>B: 轉送
    B->>B: 驗證簽章、正規化文字（去掉 @提及）、記住這個聊天室
    alt 20 秒內有人問過
        B->>B: 直接用上次的結果
    else
        B->>R: take_reading(retries=0, source="line")
        R->>C: ffmpeg 先丟前 9 張再抓 8 張（stream1，逾時改 stream2）
        R-->>B: Outcome（ok / pending / unknown_digit / capture_failed…）
    end
    B->>B: 截圖複製到 data/public/<隨機名>.jpg
    B->>L: reply（文字 + 圖片網址）※ 免費
    L->>CF: 下載 /img/<隨機名>.jpg
    L-->>U: 度數 + 截圖（只回在發問的那個聊天室）
```

- 只有整句完全等於關鍵字（`報瓦斯`、`瓦斯度數`、`瓦斯表`）才會回應；`瓦斯說明` 回說明文字。
- 回覆權杖有時效，所以只試一次、不重試。

## 6.2 排程 + 定期回報

v0.13.0 起預設每小時整點讀一次（`[schedule] interval_min = 60`）。每個時段各自判斷「有沒有成功或待確認的讀數」，不再用「今天已經有一筆」把後面的小時略過。重試若會跨過下一個時段就停止。

副作用只在參考時間（預設 12:00）之後做，而且各做一次：Discord 週報每週、欣泰帳單每天。雙月回報日則在 `[gasline] time` 過後送度數，每期成功一次；當天失敗可再試，Discord 失敗一天一則。時段因為已經有紀錄而略過時，不會發讀表失敗警告。連續失敗的 Discord 提醒一天最多一則。

下面的序列圖是更早、每天只讀一次的流程，保留當背景；現行規則以上面兩段為準。

## 6.2.1 舊版：每天一次 + LINE 回報

```mermaid
sequenceDiagram
    participant S as DailyScheduler
    participant R as take_reading
    participant P as Reporter
    participant L as LINE

    Note over S: 每天 12:00（可在儀表板改）
    S->>S: 今天已經有排程讀數（ok / pending）？→ 略過
    loop 最多 7 次（失敗每 5 分鐘重試）
        S->>R: take_reading(source="schedule")
        alt ok 或 pending
            R-->>S: Outcome
        else 失敗 / 誤讀
            S->>S: 等 5 分鐘
        end
    end
    S->>P: on_scheduled_reading(Outcome)
    alt 不是回報日 / 這期已報過
        P->>P: 什麼都不做
    else 讀數不是 ok（失敗或待確認）
        P->>P: 記錄警告，這期不報、不補報
    else
        P->>L: push 到每個已知聊天室（群組 + 一對一）
        P->>P: reports 表記一筆（每期只報一次）
    end
```

- 程式啟動時如果已經過了 12:00、今天還沒有讀數，會補做一次讀數（補做的不觸發 LINE 回報，但會觸發 Discord 週報）。

### Discord 週報（`weekly.py`）

排程讀完（含重試）或啟動補讀後，`WeeklyReporter.on_scheduled_reading(Outcome)` 也會被呼叫：

1. 今天不是 `[weekly] weekday`（預設週一）、`.env` 沒有 `DISCORD_WEBHOOK_URL`、或 `notices` 表已有 `weekly-<日期>` 的 sent → 不做事。
2. Outcome 是 ok（或 None 但今天已有排程的 ok 讀數）→ 成功；否則（截圖失敗、數字不確定、誤讀、待確認）→ 開頭加「⚠️ 本次截取資料失敗」和原因。
3. 用全部 ok 讀數的每日代表值（`daily_points`，和儀表板同一套）整理今天和前 7 天：每天中午度數與用量、這週用量與平均、和上週平均比、本期氣費估算。有幾天的資料就算幾天。
4. 用 Webhook 發出（成功時附這次截圖），結果記到 `notices` 表。

手動預覽 / 補發：`python -m gas_meter weekly [--send] [--day YYYY-MM-DD]`。

### 欣泰石油氣帳單歷史（`htgas.run_sync`）

每天中午排程讀完後，`app._run_htgas_sync` 在背景執行緒依序做帳單查詢和官網氣價核對。兩邊各自捕捉錯誤：帳單失敗或沒設帳號，仍會查氣價；氣價失敗不影響讀表、帳單、週報和自動回報。

`htgas.run_sync(cfg)`：

1. `load_settings()` 從 `.env` 讀 `HTGAS_USER_NO`（9 碼）、`HTGAS_USER_NAME`，缺一就 log 一行後 return。
2. 開 [查詢頁](https://www.htgas.com.tw/officialweb/OFFICIALWEB/UserQueryQ.aspx) 拿 `__VIEWSTATE` + session cookie。
3. POST `DataReceiver.ashx` with `_txtActionType=getToken` → 回 `token^tokenC`。
4. GET `CImage.aspx?_txtTokenC=<tokenC>` 拿 4 碼數字驗證碼（JPEG，380×75）。
5. `ddddocr` 離線辨識；位數不是 4 → 直接丟掉從第 3 步重來。
6. POST `DataReceiver.ashx` with `_txtActionType=setData` + token + 辨識出的 4 碼 → 回 `"ok"` 或「驗證碼錯誤」。
7. 驗證碼錯 → 從第 3 步重來；預設最多試 5 次（`[htgas] max_captcha_retries`）。
8. POST `MDSAPI/Proxy.ashx` with JSON body（`USERDIS`=前 2 碼、`USERSNO`=後 7 碼、`USERNAME`=戶名） → 回 JSON：
   `data[0].Exists_Name_No`（用戶是否存在）、`data[0].history`（歷史清單，欄位 `RPR_BILL_YMX` / `UCD_COLT_PNT` / `RPR_RBLL_DRG` / `RPR_FEE_ALL` / `RPR_STATUS`）。
9. 用 `storage.upsert_htgas_bills` 寫入 `htgas_bills`（同一期 `RPR_STATUS` 從「未繳」變「已繳」會 UPDATE）。
10. `storage.record_htgas_sync` 寫入 `htgas_sync`（單筆，記 last_ok_at / last_error / captcha_tries）。

兩次查詢間最少 60 秒（`MIN_INTERVAL`），避免被狂點。手動測試：`python -m gas_meter htgas`。

### 欣泰官網氣價（`gasprice.run_daily`）

同一天、同一個背景工作接著跑：

1. `[billing] auto_price` 為 false 就跳過抓頁（沒寫這個鍵當作 true）。
2. GET `https://www.htgas.com.tw/`（有 timeout），先拿掉 HTML 註解，只解析「最新氣費價格」卡片：生效日（民國年 + 1911）與「一般、商業用戶」單價。不採用工業用戶價格。
3. 單價相同：不改設定、不通知，`price_since` 也不動。
4. 單價不同且生效日已到：`config.update_config()` 寫入 `price_per_m3` 與官網生效日，Discord 發一則（舊價、新價、生效日）。
5. 生效日在未來：先不改。
6. 抓不到、解析失敗、單價不在 5～30 元、或一次變動超過 30%：保留舊價。連續 3 天失敗才發一則 Discord；超出範圍的同一個價格只通知一次。狀態在 `data/gasprice.json`。
7. 再核對新一期帳單：金額和「度數 × 單價 + 每期基本費」差超過 5 元就提醒一次。第一次上線時已有的舊帳單不通知。

### 抄表日也發到 Discord（`WeeklyReporter.on_report_day`）

排程讀完後的順序：LINE 定期回報（`Reporter`）→ Discord 抄表日回報 → Discord 週報 → 欣泰帳單查詢。
回報日（同 `[report]`）中午：成功就把 LINE 那段文字（`[report] message`）＋截圖發到 Discord，並附「LINE 有沒有發出去」（查 `reports` 表）；
失敗或待確認就發提醒「LINE 這期沒有報，請自己看表回報抄表員」。每期一次（`notices` 的 `bimonthly-YYYY-MM`）。

### 儀表板的手動回報按鈕

| 按鈕 | API | 會截圖？ | 發到 |
|---|---|---|---|
| 在 LINE/Discord 中報一次（含立即） | `POST /api/report-now` | 會：`take_reading(source="dashboard")`，不是 ok 就不發 | LINE 只發一對一的好友（`Reporter.button_targets`，不發群組）＋ Discord（度數＋截圖，`send_reading`） |
| 在 Discord 中週報（純 DB） | `POST /api/discord-report {"kind":"weekly"}` | 不會，只讀資料庫 | Discord：今天和前 7 天 |
| 在 Discord 中月報（純 DB） | `POST /api/discord-report {"kind":"monthly"}` | 不會，只讀資料庫 | Discord：今天和前 30 天（連續 3 天以上沒資料併成一行） |

手動發的都記在 `notices` 表（`manual-…`），不會擋掉週一的自動週報。
- 回報日：`[report] months` 裡的月份、`day` 日（超過當月天數就用月底）。

## 6.3 合理性檢查與待確認

```mermaid
sequenceDiagram
    participant R as take_reading
    participant K as check
    participant DB as SQLite

    R->>DB: 上一筆確認讀數 B、所有歷史
    R->>K: caps_from(歷史) → 平日 / 週末每日上限
    R->>K: judge(新讀數 N, B)
    K-->>R: ok / pending / rejected（+ 原因）
    R->>DB: 寫入 N
    R->>DB: B 之後的待確認讀數 P1…Pn
    R->>K: resolve(B, P1…Pn, N)
    alt N 是 ok
        K-->>R: 夾在 B 和 N 中間的 P → ok；夾不進去 → rejected
    else N 是 pending，且最後 3 筆待確認彼此接得上、跨 6 小時以上
        K-->>R: 3 筆一起 ok；如果都比 B 小 → B 改成 rejected
    end
    R->>DB: 更新狀態（備註寫原因）
```

## 6.4 在儀表板教小數

```mermaid
sequenceDiagram
    actor O as 屋主
    participant D as 儀表板
    participant T as templates/decimal
    participant DB as SQLite

    D->>O: 顯示最近一次小數格放大圖、讀到的 1533.4?
    O->>D: 輸入「46」按「教它」
    D->>T: data/decimal_cells/<時間>_d1.png → templates/decimal/4/<時間>_d1.png<br/>_d2.png → templates/decimal/6/…
    D->>DB: 那筆紀錄的小數改成 46、value 改成 1533.46
    Note over T: 下一次讀數就會用新樣本比對
```

整數的樣本用命令列建立：`python -m gas_meter label 1534 --image data/unknown/<檔名>.jpg`。

## 6.4.1 連續讀取 30 分鐘（`boost.py`）

1. `POST /api/boost` 開一條背景執行緒，每 60 秒一筆，共 30 筆（第 1 筆到第 30 筆相隔 29 分鐘）。同一時間只跑一次；進行中再 `POST` 一次就多 30 筆，最多 360 筆，加到上限或正在收尾時回 409。
2. 每一筆走平常的 `take_reading`（來源 `boost`）。中間的筆數只拍一次，讀不好就等下一分鐘。第一筆和最後一筆讀不全、或接不上（倒退、每分鐘快過 0.1 度）就隔 4 秒重拍，最多 4 次，只留最後採用的那筆。重拍兩次都一樣，表示錯的是前一筆，照收。按「提早結束」會當場再讀一筆當最後一筆。
3. 讀完後 `settle()` 挑出彼此接得上的最長一串：接不上的標成誤讀，被前面的誤讀連累成可疑的改回成功，前後度數相同的空缺補上。手動改過的不動。整串比開始前的度數還小時不改狀態，只算小計。
4. 小計不存資料庫，每次用讀數重算，所以之後編輯讀數會跟著變；單價用開始當下的。
5. 程式重啟會中斷，下次啟動時收尾，已讀到的照樣算小計。

整點排程照常讀一次，兩邊用同一把鎖輪流截圖；連續讀取期間整點那次失敗不重試。連續讀取不會發「讀數可疑」的 Discord 提醒。

## 6.5 部署

```mermaid
sequenceDiagram
    participant M as Mac（./deploy.sh）
    participant N as NAS
    participant D as Docker
    participant L as LINE

    M->>N: ssh qnap-gas：tar 傳程式碼（不含 config/ data/ templates/ .env）
    N->>D: BUILD_TIME=… docker compose up -d --build
    D->>D: 建映像檔、重建容器
    D->>D: 啟動：排程、儀表板、cloudflared
    D->>L: 新的通道網址 → 更新 Webhook，等到 LINE 連得到
```

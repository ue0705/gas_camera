# 5. 建構區塊視圖（Building Block View）

## 5.1 第一層：整體

```mermaid
flowchart TB
    subgraph gas_meter[gas_meter 套件]
        main[__main__<br/>命令列]
        bot[line_bot<br/>LINE Bot + 通道 + 啟動]
        sched[scheduler<br/>每日排程]
        rep[report<br/>定期回報]
        dash[dashboard<br/>儀表板 API + 網頁]
        reading[reading<br/>讀一次度數]
        cap[capture<br/>截圖]
        dig[digits<br/>整數比對]
        dec[decimals<br/>小數比對]
        chk[check<br/>合理性檢查]
        bil[billing<br/>氣費估算]
        sto[storage<br/>SQLite]
        cfg[config<br/>設定檔]
    end

    main --> reading
    main --> bot
    bot --> sched
    bot --> rep
    bot --> dash
    bot --> reading
    sched --> reading
    sched -- 讀完通知 --> rep
    rep --> bot
    dash --> reading
    reading --> cap
    reading --> dig
    reading --> dec
    reading --> chk
    reading --> sto
    dash --> sto
    dash --> bil
    rep --> sto
    chk --> sto
    cfg -.-> reading & bot & sched & rep & dash
```

## 5.2 模組職責

| 模組 | 職責 | 重要介面 |
|---|---|---|
| `__main__.py` | 命令列：讀一次、`label`（建整數樣本）、`templates`、`bot` | `main()` |
| `config.py` | 讀 `config.toml` + `.env`；儀表板改設定時只改指定的鍵、保留註解 | `load_config()`、`load_section()`、`update_config()` |
| `capture.py` | ffmpeg 從 RTSP 抓多張畫面 → 中位數合成 → 存原始解析度與 1280x720 兩張；串流備援與重試 | `grab_frame(urls, out, timeout, retries, frames)`、`full_path()` |
| `digits.py` | 整數：切格子、和 `templates/0~9` 比對、自動判斷畫面是否上下顛倒 | `read_digits()`、`Templates`、`Reading` |
| `decimals.py` | 小數：從原始解析度切格子、放大、CLAHE 增強、和 `templates/decimal/0~9` 比對；存增強圖供教學 | `read_decimals()`、`save_cells()` |
| `learn.py` | 整數有 `?` 時用上一筆確認讀數推算度數、檢查字是否在格子中間、自動存 `auto_` 樣本；誤讀時刪掉 | `infer()`、`teach()`、`forget()` |
| `check.py` | 合理性檢查：依歷史用量算上限、判定 ok / pending / rejected、用後續讀數證實或推翻待確認讀數 | `caps_from()`、`judge()`、`resolve()` |
| `billing.py` | 讀 `[billing]`：單價、基本費、幾個月一期；算本期（上一個抄表日 ~ 下一個抄表日）到目前的氣費與照目前速度的推估 | `load_billing()`、`period_estimate()`、`billing_payload()` |
| `reading.py` | 一次完整讀數流程（截圖 → 整數 → 小數 → 檢查 → 記錄 → 處理待確認）；全域鎖 | `take_reading()` → `Outcome` |
| `storage.py` | SQLite：讀數、聊天室、回報紀錄；自動補欄位；匯入舊 CSV | `append_record()`、`last_ok_record()`、`set_status()`… |
| `scheduler.py` | 每日固定時間讀一次、失敗重試、啟動時補做；設定改了立即重排。還有數字沒學會時每 2 小時多讀一次 | `DailyScheduler.run()`、`reload()`、`LearnScheduler` |
| `report.py` | 判斷是不是回報日、每期只報一次、決定送給誰 | `Reporter.on_scheduled_reading()`、`report_now()` |
| `weekly.py` | Discord 週報：整理今天和前 7 天的每日度數、用量、估計氣費；中午失敗也發並提醒；每週只發一次 | `WeeklyReporter.on_scheduled_reading()`、`send_db_report()`、`send_reading()`、`build_message()`、`send_discord()` |
| `htgas.py` | 查欣泰石油氣帳單歷史（ddddocr 認驗證碼、`MDSAPI/Proxy.ashx` 拿 JSON）；排程讀表後觸發，一天最多一次 | `run_sync()`、`sync_bills()`、`load_settings()`、`Bill` |
| `line_bot.py` | LINE Webhook、關鍵字、記住群組 / 使用者、回覆與推播、Cloudflare 通道、紀錄檔、啟動所有服務 | `run_bot()`、`GasBot`、`format_outcome()` |
| `dashboard.py` + `dashboard.html` + `logs.html` | 儀表板 API 與單頁網頁（純 HTML/SVG/JS，沒有前端框架） | `create_dashboard()`、`build_payload()` |

## 5.3 第二層：`reading.take_reading()` 內部

```mermaid
flowchart LR
    A[截圖<br/>capture.grab_frame] -->|失敗| F1[capture_failed]
    A --> B[整數比對<br/>digits.read_digits]
    B -->|有 ?| F2[unknown_digit<br/>截圖存 data/unknown]
    B --> C[小數比對<br/>decimals.read_decimals]
    C --> D[合理性檢查<br/>check.judge]
    D -->|超過 max_increase| F3[rejected]
    D -->|不合理| P[pending<br/>截圖存 data/pending]
    D --> OK[ok]
    P --> R[check.resolve<br/>處理之前的待確認]
    OK --> R
```

## 5.4 資料

| 位置 | 內容 | 版控 |
|---|---|---|
| `config.toml` | 所有可調參數（攝影機、格子位置、門檻、排程、回報、儀表板） | ✅（NAS 上另有一份 `config/config.toml`） |
| `.env` | `RTSP_URL`、`LINE_CHANNEL_SECRET`、`LINE_CHANNEL_ACCESS_TOKEN`、`LINE_ALLOWED_IDS` | ❌ 機密 |
| `templates/0~9/*.png` | 整數樣本（`auto_` 開頭是自動學的） | ✅ |
| `templates/decimal/0~9/*.png` | 小數樣本（增強後的 28x40 灰階圖） | ✅ |
| `data/gas.db` | 讀數、聊天室、回報紀錄 | ❌ |
| `data/latest.jpg`、`latest_full.jpg` | 最新截圖（1280x720 / 原始解析度） | ❌ |
| `data/unknown/`、`pending/`、`rejected/` | 有問題的截圖 | ❌ |
| `data/learned/` | 自動學新數字時的截圖（事後檢查用） | ❌ |
| `data/decimal_cells/` | 每次讀數的小數格增強圖（教數字用，保留最近 300 次） | ❌ |
| `data/gas.log` | 執行紀錄（1 MB × 3 輪替） | ❌ |

### 資料表

```mermaid
erDiagram
    readings {
        int id PK
        text time "本地時間 ISO"
        int reading "整數部分"
        real value "含小數"
        text decimals "讀到的小數位，例如 46"
        text status "ok / pending / rejected / unknown_digit / capture_failed"
        text source "schedule / line / cli / dashboard / report / manual / learn"
        text note
        text image "有問題時保留的截圖"
        text cells "小數格圖檔名前綴"
    }
    chats {
        text chat_id PK "U… 使用者 / C… 群組 / R… 聊天室"
        text kind "user / group / room"
        text joined_at
        text left_at "離開或封鎖時填入"
        text name "群組名稱 / 好友顯示名稱（向 LINE 查）"
    }
    reports {
        int id PK
        text period "2026-12 或 manual"
        text time
        text chat_id
        real reading
        text status "sent / failed"
        text note
    }
    notices {
        int id PK
        text key "weekly-2026-12-14 或 manual-…"
        text time
        text status "sent / failed"
        text note
    }
```

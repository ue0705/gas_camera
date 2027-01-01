# 5. 建構區塊視圖（Building Block View）

## 5.1 第一層：整體

```mermaid
flowchart TB
    subgraph gas_meter[gas_meter 套件]
        main[__main__<br/>命令列]
        app[app<br/>啟動入口]
        sched[scheduler<br/>每日排程]
        wk[weekly<br/>Discord 週報]
        htgas[htgas<br/>欣泰：帳單查詢]
        gprice[gasprice<br/>官網氣價]
        gasline[gasline<br/>抄表網頁回報]
        dash[dashboard<br/>儀表板 API + 網頁]
        health[health<br/>整體健康]
        reading[reading<br/>讀一次度數]
        cap[capture<br/>截圖]
        dig[digits<br/>整數比對]
        ocr[ocr<br/>本機 Tesseract]
        dec[decimals<br/>小數比對]
        chk[check<br/>合理性檢查]
        bil[billing<br/>氣費估算]
        sto[storage<br/>SQLite]
        cfg[config<br/>設定檔]
    end

    main --> reading
    main --> app
    main --> htgas
    main --> gasline
    dash --> gasline
    app --> sched
    app --> dash
    sched --> reading
    sched -- 讀完通知 --> wk
    sched -- 讀完通知 --> htgas
    sched -- 讀完通知 --> gprice
    sched -- 讀完通知 --> gasline
    gasline --> sto
    htgas --> sto
    gprice --> sto
    gprice --> cfg
    wk --> sto
    dash --> reading
    reading --> cap
    reading --> dig
    reading --> ocr
    reading --> dec
    reading --> chk
    reading --> sto
    dash --> sto
    dash --> health
    health --> sto
    dash --> bil
    dash --> htgas
    chk --> sto
    cfg -.-> reading & app & sched & wk & htgas & gprice & dash
```

## 5.2 模組職責

| 模組 | 職責 | 重要介面 |
|---|---|---|
| `align.py` | 讀數前對齊：平常沿用 `data/align_state.json`；連續失敗才重跑單應／模板，並檢查數字窗是否健全 | `align_frame()`、`rectify()`、`save_reference()`、`test-align` |
| `__main__.py` | 命令列：讀一次、`label`（建整數樣本）、`templates`、`templates-fix`、`eval`、`set-align-ref`、`weekly`、`htgas`、`gasline-report`、`run` | `main()` |
| `config.py` | 讀 `config.toml` + `.env`；儀表板改設定時只改指定的鍵、保留註解 | `load_config()`、`load_section()`、`update_config()` |
| `capture.py` | ffmpeg 從 RTSP 連上後先丟掉暖機張數，再抓多張畫面 → 中位數合成 → 存原始解析度與 1280x720 兩張；串流備援與重試 | `grab_frame(urls, out, timeout, retries, frames, warmup_frames)`、`full_path()` |
| `digits.py` | 整數：切格子、和 `templates/0~9` 比對、自動判斷畫面是否上下顛倒 | `read_digits()`、`Templates`、`Reading` |
| `ocr.py` | 對齊後的整數窗送進本機 Tesseract，和樣本比對逐位對過。小數預設不跑 | `cross_check_integers()`、`reconcile_integer()`、`preprocess_counter()` |
| `boost.py` | 連續讀取：每分鐘一筆，頭尾兩筆讀不好會重拍；結束時挑出彼此接得上的最長一串，算小計。存在 `boosts`、`boost_shots` 兩張表 | `Booster`、`boost_payload()` |
| `decimals.py` | 小數：從原始解析度切格子、放大、CLAHE 增強、只取窗內的字和 `templates/decimal/0~9` 比對；存增強圖供教學 | `read_decimals()`、`save_cells()` |
| `learn.py` | 整數有 `?` 時用上一筆確認讀數推算度數、檢查字是否在格子中間、自動存 `auto_` 樣本；誤讀時刪掉 | `infer()`、`teach()`、`forget()` |
| `check.py` | 合理性檢查：依歷史用量算上限、判定 ok / pending / rejected、用後續讀數證實或推翻待確認讀數 | `caps_from()`、`judge()`、`resolve()` |
| `billing.py` | 讀 `[billing]`：單價、基本費、幾個月一期；算本期（上一個抄表日 ~ 下一個抄表日）到目前的氣費與照目前速度的推估 | `load_billing()`、`period_estimate()`、`billing_payload()` |
| `gasprice.py` | 每天抓欣泰官網首頁，解析「最新氣費價格」的一般／商業用戶單價與生效日；必要時更新設定並通知。新帳單金額差太多只提醒 | `parse_latest_price()`、`run_daily()`、`check_new_bills()` |
| `reading.py` | 一次完整讀數流程（截圖 → 對齊 → 整數 → 小數 → 檢查 → 記錄 → 處理待確認）；全域鎖 | `take_reading()` → `Outcome` |
| `storage.py` | SQLite：讀數、聊天室、回報紀錄；自動補欄位；匯入舊 CSV | `append_record()`、`last_ok_record()`、`set_status()`… |
| `scheduler.py` | 預設每小時整點讀一次（`interval_min`；0 則用 `daily_times`）。失敗只在該時段內重試。啟動時補現在這個時段。主排程已經夠密時，學習排程不再另外多讀 | `DailyScheduler.run()`、`execute_slot()`、`plan_side_effects()`、`LearnScheduler` |
| `weekly.py` | Discord 週報：整理今天和前 7 天的每日度數、用量、估計氣費；中午失敗也發並提醒；每週只發一次 | `WeeklyReporter.on_scheduled_reading()`、`send_db_report()`、`send_reading()`、`build_message()`、`send_discord()` |
| `htgas.py` | 欣泰石油氣：查帳單歷史（`run_sync`，一天一次）；ddddocr 認驗證碼；抄表日設定 | `run_sync()`、`load_settings()`、`load_read_day_settings()`、`is_read_day()` |
| `gasline.py` | 雙月回報：Playwright 登入 LINE、填整數度數、存截圖與 HTML；每期成功一次 | `run_report()`、`plan_auto_report()`、`classify_page()` |
| `app.py` | 啟動入口。排程讀完後由 `handle_scheduled_run` 決定副作用：週報每週一次、帳單與官網氣價每天一次、回報日送度數。時段被略過不算讀數失敗 | `run_app()`、`handle_scheduled_run()` |
| `health.py` | 儀表板整體健康：最新讀表是否成功且未過期、每日帳單／氣價是否成功、雙月回報是否失敗未補；並提供每項同步的時間與原因 | `evaluate_health()`、`dashboard_health()` |
| `dashboard.py` + `dashboard.html` + `logs.html` + `portal.html` | 儀表板 API 與單頁網頁（純 HTML/SVG/JS，沒有前端框架）；`/` 是外殼頁（左側選單 + iframe，收合成手機上方橫向 tab），實際儀表板內容在 `/dashboard`；選單的其他連結來自 `config.toml` 的 `[[portal.links]]` 清單。`/api/data` 含 `health`；風景上的太陽／月亮用笑臉或哭臉表示 | `create_dashboard()`、`build_payload()` |

## 5.3 第二層：`reading.take_reading()` 內部

```mermaid
flowchart LR
    A[截圖<br/>capture.grab_frame] -->|失敗| F1[capture_failed]
    A --> B[整數比對<br/>digits.read_digits]
    B --> O[本機 OCR<br/>ocr.cross_check_integers]
    O -->|OCR 四位高信心且不同| F2
    B -->|有 ? 且 OCR 沒補上| F2[unknown_digit<br/>截圖存 data/unknown]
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
| `config.toml` | 所有可調參數（攝影機、格子位置、門檻、排程、週報、欣泰帳單查詢、儀表板） | ✅（NAS 上另有一份 `config/config.toml`） |
| `.env` | `RTSP_URL`、`DISCORD_WEBHOOK_URL`、`HTGAS_USER_NO` / `_NAME` | ❌ 機密 |
| `templates/0~9/*.png` | 整數樣本（`auto_` 開頭是自動學的） | ✅ |
| `templates/decimal/0~9/*.png` | 小數樣本（增強後的 28x40 灰階圖） | ✅ |
| `data/gas.db` | 讀數、聊天室、回報紀錄 | ❌ |
| `data/latest.jpg`、`latest_full.jpg` | 最新截圖（1280x720 / 原始解析度） | ❌ |
| `data/unknown/`、`pending/`、`rejected/` | 有問題的截圖 | ❌ |
| `data/learned/` | 自動學新數字時的截圖（事後檢查用） | ❌ |
| `data/decimal_cells/` | 每次讀數的小數格增強圖（教數字用，保留最近 1000 次） | ❌ |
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
        text status "ok / pending / suspect / misaligned / rejected / unknown_digit / capture_failed"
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

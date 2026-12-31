# 4. 解決方案策略（Solution Strategy）

| 目標 / 問題 | 策略 | 細節 |
|---|---|---|
| 零費用辨識 | **逐位樣本比對**（OpenCV `matchTemplate`）為主，本機 Tesseract 交叉檢查 | 格子位置固定，用實際截圖的樣本比對。同一條整數窗再送進離線 Tesseract：一致就提高把握，模板有 `?` 且 OCR 四位都讀到時才由 OCR 補。OCR 沒讀完整或信心不足時不否決模板；四位都有高信心又不同才不採用。不呼叫雲端。見 [ADR-1](09_architecture_decisions.md#adr-1-用逐位樣本比對不用-ocr--ai)、[ADR-12](09_architecture_decisions.md#adr-12-本機-tesseract-交叉檢查) |
| 不亂報 | **門檻 + 合理性檢查** | 分數不夠 → `?`；不合理 → 「待確認」，之後用前後讀數共識或人工確認。見 [8.4](08_crosscutting_concepts.md#84-讀數合理性檢查) |
| 小數看不清 | **多張中位數 + 原始解析度 + CLAHE** | 連上後先丟掉前 9 張，再取 8 張 1080p 畫面做中位數去雜訊，從原始解析度切小數格、放大後做局部對比增強 |
| 攝影機不穩 | **stream1 優先、stream2 備援 + 重試** | 每輪先試 stream1，逾時才試 stream2；排程失敗每 5 分鐘重試，最多 6 次 |
| 沒有公開 IP | **Cloudflare 臨時通道** | 啟動時開 `cloudflared`，解析出網址後自動更新 LINE Webhook |
| 不額外花 LINE 額度 | **關鍵字用 reply、定期才用 push** | reply 免費；定期回報每兩個月一次 |
| 無人值守 | **單一容器、自動重啟、健康檢查** | `restart: unless-stopped`、HEALTHCHECK 打 `/api/settings`；排程啟動時會補做當天漏掉的讀數 |
| 好維運 | **儀表板就是控制台** | 執行紀錄頁、設定表單、教數字、確認讀數；`deploy.sh` 一行部署；NAS 上的設定 / 資料 / 樣本不會被部署覆蓋 |
| 資料簡單可靠 | **SQLite 單檔** | `data/gas.db`，不用另外架資料庫 |

整體是一個 Python 程序（`python -m gas_meter bot`），裡面跑四條執行緒：

1. LINE Webhook 伺服器（Flask，`127.0.0.1:8765`）
2. Cloudflare 通道監看（`cloudflared` 子程序）
3. 每日排程（`DailyScheduler`，接著呼叫 `Reporter`）
4. 儀表板伺服器（Flask + werkzeug，`0.0.0.0:8788`）

所有「讀一次度數」都走同一個函式 `take_reading()`，用一把鎖確保同時只開一條 RTSP 串流。

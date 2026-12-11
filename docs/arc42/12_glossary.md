# 12. 術語表（Glossary）

| 名詞 | 說明 |
|---|---|
| 瓦斯小幫手 | 這個 LINE Bot 的名稱，也是整個系統的名稱 |
| 度數 | 瓦斯表的累計用量，單位 m³（立方公尺）。4 位整數 + 3 位小數，本系統讀整數與前兩位小數 |
| 讀數（reading） | 一次截圖辨識的結果，存在 `readings` 表 |
| 確認讀數（ok） | 通過合理性檢查（或後來被證實）的讀數；只有它會拿來比較、算用量、回報 |
| 待確認（pending） | 讀到了，但比上次少或增加量超過合理範圍；等後續讀數或人工決定 |
| 誤讀（rejected） | 判定讀錯的讀數 |
| 數字不確定（unknown_digit） | 有一位整數的比對分數不夠高，顯示 `?` |
| 截圖失敗（capture_failed） | 攝影機連不上或逾時 |
| 樣本（template） | 從實際截圖切下來、已知是哪個數字的小圖；整數在 `templates/0~9/`，小數在 `templates/decimal/0~9/` |
| 教數字 | 告訴系統某張截圖的某一位是哪個數字，存成新樣本 |
| 格子（cell） | 一位數字在畫面上的固定矩形範圍 |
| 搜尋範圍（search_margin） | 格子往外多比對的像素，容許攝影機稍微偏移 |
| 分數（score） | 樣本比對的相關係數，1.0 = 完全一樣 |
| 差距（margin） | 最像的數字和第二像的數字的分數差 |
| CLAHE | Contrast Limited Adaptive Histogram Equalization，局部對比增強，讓低對比的小數浮出來 |
| 中位數合成 | 多張畫面每個像素取中位數，去掉雜訊 |
| stream1 / stream2 | Tapo 攝影機的兩個 RTSP 串流：1080p / 720p |
| 基準（base） | 合理性檢查時拿來比較的上一筆確認讀數 |
| 暖機期（warmup） | 累積滿 14 天每日用量之前，用寬鬆上限的期間 |
| 回報日 | `[report]` 設定的月份與日期（預設雙月 24 日） |
| 期（period） | 一次定期回報，例如 `2026-12`；儀表板手動回報記成 `manual` |
| reply / push | LINE 的回覆訊息（免費）與主動推播（計入每月額度） |
| Webhook | LINE 收到訊息時呼叫的網址（`https://<通道>/callback`） |
| 臨時通道 | Cloudflare Quick Tunnel，`*.trycloudflare.com`，免註冊、每次啟動網址不同 |
| 儀表板 | `http://<NAS IP>:8788` 的網頁控制台 |
| deploy.sh | 從 Mac 把程式更新到 NAS 並重建容器的腳本 |

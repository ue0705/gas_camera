# 3. 系統範圍與情境（Context and Scope）

## 3.1 業務情境

```mermaid
flowchart LR
    owner([屋主])
    group([LINE 群組成員<br/>抄表員])
    meter[[瓦斯表]]
    cam[Tapo C100 攝影機]
    sys((瓦斯小幫手))
    line[LINE Messaging API]

    meter -. 拍攝 .-> cam
    cam -- RTSP 畫面 --> sys
    owner -- 「報瓦斯」 --> line
    group -- 「報瓦斯」 --> line
    line -- Webhook 事件 --> sys
    sys -- 回覆 / 定期推播<br/>度數＋截圖 --> line
    line --> owner
    line --> group
    owner -- 瀏覽器：儀表板、設定、教數字 --> sys
```

| 外部夥伴 | 輸入 | 輸出 |
|---|---|---|
| 瓦斯表 + 攝影機 | RTSP 影像（stream1 / stream2） | — |
| LINE 使用者 / 群組 | 文字訊息（關鍵字）、加入 / 離開群組、加好友 / 封鎖事件 | 度數文字、截圖 |
| 屋主（瀏覽器） | 立即讀取、立即回報瓦斯度數、改設定（含單價、基本費）、教小數、確認待確認讀數 | 儀表板、氣費估算、CSV、執行紀錄 |
| Discord 頻道（Webhook） | — | 每週一的週報文字＋截圖（`DISCORD_WEBHOOK_URL`） |
| 瓦斯公司（欣泰石油氣） | 帳單查詢頁、官網首頁「最新氣費價格」 | 帳單歷史；每天核對一般／商業用戶單價，有變動就更新設定。基本費仍對照帳單 |
| 抄表網頁（LINE 登入） | 登入、裝置驗證、回報結果頁 | 最新確認的整數度數（雙月回報日） |

## 3.2 技術情境

```mermaid
flowchart LR
    subgraph LAN[家裡區網 192.168.51.0/24]
        cam[Tapo C100<br/>192.168.51.42:554]
        subgraph NAS[QNAP NAS 192.168.51.230]
            app[gas-meter 容器]
        end
        browser[瀏覽器]
        mac[Mac mini<br/>開發機]
    end
    cf[Cloudflare<br/>trycloudflare.com]
    lineapi[api.line.me]
    lineapp[LINE App]

    cam -- RTSP/TCP 554 --> app
    browser -- HTTP 8788 --> app
    mac -- SSH 2201：deploy.sh --> NAS
    app -- cloudflared 往外連 --> cf
    lineapp --> lineapi
    lineapi -- HTTPS Webhook<br/>/callback --> cf --> app
    app -- HTTPS：reply / push / 設定 Webhook --> lineapi
    app -- HTTPS：週報 Webhook --> discord[discord.com]
    lineapi -- 下載截圖 /img/... --> cf
```

| 介面 | 協定 | 方向 | 備註 |
|---|---|---|---|
| 攝影機 | RTSP over TCP（ffmpeg） | 容器 → 攝影機 | 帳密在 `.env` 的 `RTSP_URL` |
| 儀表板 | HTTP，port 8788 | 區網 → 容器 | 沒有密碼，只在區網 |
| LINE Webhook | HTTPS → Cloudflare 臨時通道 → `127.0.0.1:8765/callback` | LINE → 容器 | 用 Channel secret 驗證簽章 |
| LINE API | HTTPS | 容器 → LINE | reply（免費）、push（計額度）、更新 Webhook 網址 |
| 截圖公開網址 | HTTPS `/img/<隨機檔名>.jpg` | LINE → 容器 | 檔名含隨機字串，只保留最近 20 張 |
| Discord Webhook | HTTPS POST（JSON 或 multipart 附圖） | 容器 → Discord | 網址是機密，在 `.env` 的 `DISCORD_WEBHOOK_URL`；紀錄不印網址 |
| 部署 | SSH（port 2201，金鑰 `~/.ssh/qnap_gas`） | Mac → NAS | `deploy.sh` 用 tar 傳程式碼 |

## 3.3 不在範圍內

- 其他表（水表、電表）、多台攝影機。
- 對外公開的儀表板、使用者登入。
- 每次讀取失敗都即時通知（屋主自己會注意）；只有週一的 Discord 週報會提醒「本次截取資料失敗」。

# 7. 部署視圖（Deployment View）

## 7.1 基礎設施

```mermaid
flowchart TB
    subgraph home[家裡區網]
        cam["Tapo C100<br/>192.168.51.42<br/>RTSP :554"]
        subgraph nas["QNAP TS-673A（192.168.51.230，x86_64，QTS）"]
            subgraph cs[Container Station / Docker]
                subgraph ctr["容器 gas-meter（image gas-meter:latest）"]
                    p1["python -m gas_meter bot"]
                    p2[cloudflared]
                end
            end
            vol[("/share/Container/gas-meter<br/>config/ data/ templates/ .env")]
        end
        mac["Mac mini M4<br/>開發 + deploy.sh"]
    end
    cf[(Cloudflare)]
    line[(LINE Platform)]

    ctr --- vol
    p1 -- RTSP --> cam
    p2 -- outbound --> cf
    line -- webhook --> cf
    mac -- "SSH :2201（金鑰）" --> nas
```

## 7.2 容器

| 項目 | 設定 |
|---|---|
| 映像檔 | 兩階段建置：builder 用 uv 安裝套件；runtime 是 `python:3.12-slim` + ffmpeg + tzdata + tesseract-ocr（本機整數 OCR）+ Playwright Chromium（抄表網頁 LINE 登入）。NAS 是 x86_64 |
| 建置位置 | 在 NAS 上建置（`docker compose up -d --build`），所以不受 Mac 是 ARM 影響 |
| 啟動指令 | `docker-entrypoint.sh` → 沒有 `config/config.toml` 就複製預設值 → `python -m gas_meter bot` |
| Port | `8788:8788`（儀表板）。LINE Webhook 的 8765 只在容器內，透過 cloudflared 出去 |
| Volume | `./data` → `/app/data`、`./templates` → `/app/templates`、`./config` → `/app/config` |
| 環境 | `env_file: .env`、`TZ=Asia/Taipei`、`GAS_CONFIG=/app/config/config.toml`、`GAS_BUILD_TIME`（建置時帶入） |
| DNS | `1.1.1.1`、`8.8.8.8`（QNAP 內建 DNS 轉送查不到外部） |
| 重啟 | `restart: unless-stopped` |
| 健康檢查 | 每分鐘 GET `http://127.0.0.1:8788/api/settings` |
| Docker 紀錄 | json-file，5 MB × 3 |

## 7.3 NAS 上的檔案

```
/share/Container/gas-meter/
├── Dockerfile, compose.yaml, pyproject.toml, uv.lock, gas_meter/ …   ← deploy.sh 覆蓋
├── config.toml                ← deploy.sh 覆蓋（只當作映像檔裡的預設值）
├── config/config.toml         ← 實際使用的設定（儀表板會寫回）；部署不覆蓋
├── data/                      ← 資料庫、截圖、紀錄；部署不覆蓋
├── templates/                 ← 數字樣本；部署不覆蓋
└── .env                       ← 機密；部署不覆蓋
```

> `config.toml` 新增區段時，NAS 的 `config/config.toml` 不會自動更新；程式對缺少的區段有預設值，
> 但要啟用新功能需要手動把新區段加進 NAS 的設定（見 [維運手冊](../runbook.md#新增設定區段)）。

> 每次 `docker compose up --build` 都會讓舊的 `gas-meter:latest` 變成 `<none>` 映像檔（約 900 MB）。
> `deploy.sh` 建置失敗會重試；確認 `/api/data` 的 version 與本機相同後，才用 `docker image prune --filter label=com.docker.compose.project=gas-meter` 只清這個專案的舊映像檔，
> 再用 `docker builder prune -f` 清掉建置快取（不常部署，寧可每次慢一點；實測一般約 40 秒、完全從頭約 5 分鐘）。建置三次都失敗時不清，也不印「已更新」。

## 7.4 環境對照

| | 開發（Mac） | 正式（NAS） |
|---|---|---|
| 執行方式 | `uv run python -m gas_meter …` | Docker 容器 |
| 設定 | `./config.toml` | `config/config.toml` |
| LINE Bot | **不要同時跑**（同一個 Channel 只能有一個 Webhook） | 正式在這裡跑 |
| 儀表板 | 可以用 `bot --no-line` 測試 | `http://192.168.51.230:8788` |

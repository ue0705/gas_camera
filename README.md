# 瓦斯小幫手（gas_camera）

用一台對著瓦斯表的 TP-Link Tapo C100 攝影機，自動讀出瓦斯表度數：
在 LINE 輸入「報瓦斯」就回覆度數與截圖、每天中午自動記錄、雙月 24 日主動回報，並有網頁儀表板。
辨識完全在本機用 OpenCV 樣本比對，**不使用任何 AI / OCR API**。

<table>
<tr>
<td width="50%" align="center"><img src="docs/images/setup.jpg" alt="Tapo C100 用支架固定在瓦斯表右前方" width="420"><br><sub><b>實際架設</b>：Tapo C100 用支架固定在瓦斯表右前方，對著度數窗（拍照時度數是 1467）</sub></td>
<td width="50%" align="center"><img src="docs/images/camera.jpg" alt="Tapo C100 拍到的瓦斯表畫面，度數 1533.46" width="420"><br><sub><b>攝影機畫面</b>：整數 1533 用 1280×720 圖讀，小數 .46 用原始 1080p 增強後讀</sub></td>
</tr>
<tr>
<td width="50%" align="center"><img src="docs/images/line.png" alt="LINE 輸入「報瓦斯」，Bot 回覆度數和瓦斯表截圖" width="320"><br><sub><b>LINE</b>：輸入「報瓦斯」回覆度數＋截圖（示意圖，依 Bot 實際回覆格式重繪，地址已遮蔽）</sub></td>
<td width="50%" align="center"><img src="docs/images/dashboard.png" alt="網頁儀表板：目前度數、瓦斯費估算、排程、每日用量與走勢" width="420"><br><sub><b>儀表板</b>：NAS 上的實際畫面（2026-12-11），含本期瓦斯費估算</sub></td>
</tr>
</table>

<sub>照片中的瓦斯表表號與檢定貼紙已打馬賽克。</sub>

- 📐 架構文件（arc42）：[docs/arc42/](docs/arc42/README.md)
- 🛠 維運手冊：[docs/runbook.md](docs/runbook.md)
- 🤖 給 Claude Code 的專案說明：[CLAUDE.md](CLAUDE.md)、[.claude/skills/gas-meter/SKILL.md](.claude/skills/gas-meter/SKILL.md)

## 功能

| 功能 | 說明 |
|---|---|
| LINE 隨問隨答 | 群組或一對一輸入「報瓦斯」（或「瓦斯度數」、「瓦斯表」），回覆度數＋截圖；在哪裡問就回在哪裡。「瓦斯說明」看說明 |
| 每日紀錄 | 每天 12:00 讀一次存進 SQLite，不發 LINE；失敗每 5 分鐘重試 |
| 定期回報 | 2、4、6、8、10、12 月 24 日中午那次讀數成功時，主動發到 LINE（失敗就不報、不補報） |
| 儀表板 | 目前度數、7 天 / 本月用量、每日用量圖、走勢圖、讀數紀錄、最新截圖、執行紀錄 |
| 線上設定 | 儀表板直接改排程時間、回報月份 / 日期 / 文字，馬上生效 |
| 小數 | 讀小數點後兩位（看不清楚的位數不猜），在儀表板教新數字 |
| 合理性檢查 | 不能變少、增加量要符合過去用量（平日 / 週末分開算）；可疑的標成「待確認」，之後自動或手動確認 |
| 瓦斯費估算 | 林口區由欣泰石油氣供氣：顯示每立方公尺單價、本期（雙月 24 日抄表）到目前的氣費、照目前速度推估的本期氣費，附官方計價說明連結 |
| 手動補讀數 | `python -m gas_meter add 2026-10-25 1514` 補一筆帳單上的抄表度數，當作本期瓦斯費的起點 |

回報文字範例（可在儀表板修改）：

```
1.地址: <地址>
2.瓦斯表度數：1533.46 m³, 截圖時間 12/11 06:54
［瓦斯表截圖］
```

## 運作方式

1. **截圖**：ffmpeg 從 RTSP `stream1`（1080p）連抓 8 張，失敗才改用 `stream2`（720p）；取中位數去雜訊，
   存原始解析度（小數用）與 1280x720（整數用）各一張。
2. **整數**：4 位各切一個固定格子，和 `templates/0~9` 的樣本比對；分數不夠就顯示 `?`。畫面上下顛倒會自動轉正。
3. **小數**：從原始解析度切出紅色小數格、放大、局部對比增強（CLAHE），和 `templates/decimal/0~9` 比對；只保留有把握的位數。
4. **檢查**：和上一筆確認讀數比較；不合理的標成「待確認」，超過 `max_increase` 的判定誤讀。
5. **記錄**：寫進 `data/gas.db`。只有確認過的讀數會拿來算用量和回報。

細節見 [arc42 第 8 章](docs/arc42/08_crosscutting_concepts.md)。

## 快速開始（Mac 開發環境）

```bash
brew install ffmpeg cloudflared
uv sync
cp .env.example .env    # 填入攝影機帳戶的 RTSP_URL、LINE 的 Channel secret / access token
```

```bash
uv run python -m gas_meter                  # 截圖並辨識一次
uv run python -m gas_meter --debug          # 另外輸出 data/debug_cells.png，檢查格子有沒有對準
uv run python -m gas_meter --image a.jpg    # 用現有圖片測試，不連攝影機
uv run python -m gas_meter templates        # 列出有哪些整數樣本
uv run python -m gas_meter label 1534 --image data/unknown/20261211_090000.jpg   # 建立整數樣本
uv run python -m gas_meter bot --no-line    # 只跑每日排程 + 儀表板（http://127.0.0.1:8788）
uv run python -m gas_meter bot              # LINE Bot + 排程 + 儀表板（正式環境在 NAS，不要同時跑）
```

## 正式環境（QNAP NAS + Docker）

| | |
|---|---|
| 儀表板 | http://192.168.51.230:8788 |
| 執行紀錄 | http://192.168.51.230:8788/logs |
| 更新程式 | `./deploy.sh`（SSH 傳程式碼、在 NAS 上重建容器；NAS 的設定 / 資料 / 樣本 / `.env` 不會被覆蓋） |
| NAS 資料夾 | `/share/Container/gas-meter`（`config/config.toml`、`data/`、`templates/`、`.env`） |

部署架構見 [arc42 第 7 章](docs/arc42/07_deployment_view.md)；狀況處理見 [維運手冊](docs/runbook.md)。

## 專案結構

```
gas_meter/
  __main__.py      命令列
  capture.py       ffmpeg 截圖、多張中位數合成、串流備援
  digits.py        整數樣本比對
  decimals.py      小數增強與比對
  check.py         合理性檢查（歷史用量上限、待確認處理）
  billing.py       瓦斯費估算（單價、基本費、本期與推估）
  reading.py       一次完整讀數流程
  storage.py       SQLite
  scheduler.py     每日排程
  report.py        雙月定期回報
  line_bot.py      LINE Bot、Cloudflare 通道、啟動所有服務
  dashboard.py     儀表板 API（dashboard.html / logs.html 是網頁）
  config.py        設定檔讀寫
templates/         數字樣本（0~9、decimal/0~9）
config.toml        所有參數（有註解）
.env.example       機密範本（實際的 .env 不進版控）
Dockerfile, compose.yaml, docker-entrypoint.sh, deploy.sh
docs/              arc42 架構文件、維運手冊
assets/            LINE Bot 頭像與產生腳本
```

## 設定

`config.toml` 每一項都有中文註解。主要區段：

| 區段 | 內容 |
|---|---|
| `[camera]` | 串流（`stream` / `fallback_stream`）、逾時、重試、一次抓幾張（`frames`） |
| `[meter]` | 整數格子位置（1280x720 座標）、比對門檻、`max_increase` |
| `[decimal]` | 小數格子位置、讀幾位、比對門檻 |
| `[check]` | 合理性檢查：暖機天數、寬鬆上限、倍數、下限、容許誤差 |
| `[line]` | 關鍵字、是否附截圖、本機 port、固定公開網址（選填） |
| `[schedule]` | 每日時間、重試、啟動補做 |
| `[report]` | 回報開關、月份、日期、文字、指定對象 |
| `[billing]` | 瓦斯公司、每度單價、基本費、幾個月一期、官方說明連結（單價和基本費也能在儀表板改） |
| `[dashboard]` | 儀表板 host / port（8788） |
| `[storage]` | 資料與樣本資料夾 |

`.env`：`RTSP_URL`、`LINE_CHANNEL_SECRET`、`LINE_CHANNEL_ACCESS_TOKEN`、`LINE_ALLOWED_IDS`（建議填入，限制誰能查詢）。

## 版本

版本號在 `pyproject.toml` 與 `gas_meter/__init__.py`（目前 0.4.1），儀表板標題旁會顯示版本與建置時間。

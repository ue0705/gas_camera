<a id="top"></a>

# 🔥 瓦斯小幫手（gas_camera）：家庭數位孿生・瓦斯篇

**中文** ｜ [English](#english)

用一台對著瓦斯表的 TP-Link Tapo C100 攝影機，自動讀出瓦斯表度數：
在 LINE 輸入「報瓦斯」就回覆度數與截圖、每天中午自動記錄、雙月 24 日主動回報、每週一發 Discord 週報，並有網頁儀表板。
辨識完全在本機用 OpenCV 樣本比對，**不使用任何 AI / OCR API**。

## 為什麼要做這個？

社區的瓦斯抄表，居然是在電梯裡貼一張紙，叫住戶自己看表、再上去填度數；漏填的還要另外加抄表員的 LINE 回報。

### 為什麼只有瓦斯這麼麻煩？

為什麼只有瓦斯這麼麻煩？電表和水表都裝在戶外，可以派人來抄；瓦斯表裝在室內，抄表員沒辦法進每一戶，只好請住戶自己報。
電表已經有可以自動回傳度數的智慧電表；智慧水表雖然也有，但要整棟住戶同意才能換，目前還不普及；
至於智慧瓦斯表，那更不用談了：台灣的瓦斯公司說穿了就是退輔會的養老天堂。
不少「欣」字頭的瓦斯公司是退輔會轉投資的，董事長、總經理長年由退役將領出任，媒體戲稱「瓦斯將軍」，監察院也調查過
（[關鍵評論網](https://www.thenewslens.com/article/7122)、[新頭殼](https://newtalk.tw/news/view/2016-12-28/80487)）。
這樣的公司不會理你什麼智慧瓦斯表；況且人工抄表一戶成本很低，換一顆智慧表卻貴得多，沒有人急著換。
既然等不到，就自己做一個。

有了這個專案，回報幾乎全自動：抄表日中午自動讀表，度數和截圖直接送到 LINE，轉傳給抄表員就好，不用再跑電梯填紙。
平常也每天記錄用量，在儀表板看每日用量、走勢和瓦斯費估算。

## 家庭數位孿生（Digital Twin）

數位孿生指的是：在數位世界裡建立一個和實體家庭同步的模型，讓家裡的能源狀態可以被看見、被分析、被即時反應。
家庭能源有三條主線：水、電、瓦斯。

**數位孿生（住家）**：這個專案是「數位孿生（住家）」裡水、電、瓦斯三項中的「瓦斯」一環。
目的是把家裡的實體表計變成資料，建立 dashboard，完成監看（現在幾度、讀取有沒有失敗、用量是否異常）與資料彙整（每日、每週、每月用量與費用），
之後水和電也用同樣的方式接進來。

| 主線 | 資料從哪裡來 | 負責的專案 |
|---|---|---|
| ⚡ 電 | 台電智慧電表（AMI），每 15 分鐘一筆 | 另一個專案「台電 AMI Dashboard」，跑在同一台 NAS 上 |
| 🔥 瓦斯 | 沒有智慧瓦斯表 → 攝影機看表、OpenCV 讀數字 | **本專案** |
| 💧 水 | 智慧水表要整棟同意，還不普及 | 規劃中 |

電有台電的 AMI 可以接；瓦斯沒有，所以用一台五百元的攝影機自己當「智慧瓦斯表」。

只有電梯裡那張紙時，你擁有的是「兩個月一個數字」；加上攝影機和 dashboard 之後，才變成每天都有資料、
可疑的讀數會標成「待確認」、讀取失敗會在 Discord 提醒、可以管控的系統。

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

## 硬體與成本

**不限品牌**：Tapo C100 支援 RTSP / ONVIF 區網串流（可以接 NAS、NVR、VLC 或智慧家庭平台）。
程式只是用 ffmpeg 從 RTSP 抓畫面，再用 OpenCV 把畫面裡的數字讀出來，所以任何支援 RTSP 串流的網路攝影機都能用。
換別的攝影機時，在 `.env` 改 `RTSP_URL`，再重新量數字格子的位置（`[meter]`）、教一次數字樣本就好。

**成本大約五百元**：整個專案只花了這台攝影機的錢（支援 RTSP 的網路攝影機通常五百元內買得到）。
程式跑在家裡原本就有的 NAS（Mac 或任何能跑 Docker 的電腦也行），LINE 回覆用免費額度，不用付任何 AI / OCR API 費用。
照片裡的鐵桿支架是為了高級感，大概一百元。XD

## 功能

| 功能 | 說明 |
|---|---|
| LINE 隨問隨答 | 群組或一對一輸入「報瓦斯」（或「瓦斯度數」、「瓦斯表」），回覆度數＋截圖；在哪裡問就回在哪裡。「瓦斯說明」看說明 |
| 每日紀錄 | 每天 12:00 讀一次存進 SQLite，不發 LINE；失敗每 5 分鐘重試 |
| 定期回報 | 2、4、6、8、10、12 月 24 日中午那次讀數成功時，主動發到 LINE **指定的抄表員群組**（儀表板下拉選單選；抄表員是 LINE 官方帳號、拉不進群組時，就發到自己的私訊並附轉傳提示，長按轉傳即可），也同步發到 Discord（失敗 LINE 不報、不補報，Discord 會提醒自己去看表） |
| Discord 週報 | 每週一中午排程讀完後，把今天和前 7 天的每日度數、用量、估計瓦斯費發到 Discord；中午讀取失敗也會發（有幾天算幾天），並提醒這次截取失敗 |
| 儀表板 | 目前度數、7 天 / 本月用量、每日用量圖、走勢圖、讀數紀錄、最新截圖、執行紀錄；預設夜色，右上角可切換日間 |
| 手動回報 | 儀表板三個按鈕：「在 LINE/Discord 中報一次（含立即）」會先截圖再發（LINE 只發給自己的私訊，不會吵到抄表員群組）；「在 Discord 中週報 / 月報（純 DB）」只用資料庫裡的紀錄整理今天和前 7 / 30 天，不截圖 |
| 線上設定 | 儀表板直接改排程時間、回報月份 / 日期 / 文字，馬上生效 |
| 小數 | 讀小數點後兩位（看不清楚的位數不猜），在儀表板教新數字 |
| 合理性檢查 | 不能變少、增加量要符合過去用量（平日 / 週末分開算）；可疑的標成「待確認」，之後自動或手動確認 |
| 瓦斯費估算 | 林口區由欣泰石油氣供氣：顯示每立方公尺單價、本期（雙月 24 日抄表）到目前的氣費、照目前速度推估的本期氣費，附官方計價說明連結 |
| 自動學新數字 | 整數出現沒看過的數字（例如 1533→1534 的 4）時，用上一次的度數推出來並自動存成樣本；還沒學齊 0～9 前每 2 小時多讀一次 |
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
   有 `?` 時用上一筆確認讀數推算：範圍內只有一個度數對得上（或距離上次很近）就採用，並把那格存成 `auto_` 樣本；轉到一半的滾輪不學。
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

`config.toml` 的 `[report] message` 裡的 `<地址>` 請換成自己的（或在儀表板「修改設定」改）。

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
  learn.py         自動學新數字（用上次度數推算）
  decimals.py      小數增強與比對
  check.py         合理性檢查（歷史用量上限、待確認處理）
  billing.py       瓦斯費估算（單價、基本費、本期與推估）
  reading.py       一次完整讀數流程
  storage.py       SQLite
  scheduler.py     每日排程、學習用讀數
  report.py        雙月定期回報
  weekly.py        Discord 週報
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
| `[learn]` | 自動學新數字：開關、多讀的間隔、門檻 |
| `[check]` | 合理性檢查：暖機天數、寬鬆上限、倍數、下限、容許誤差 |
| `[line]` | 關鍵字、是否附截圖、本機 port、固定公開網址（選填） |
| `[schedule]` | 每日時間、重試、啟動補做 |
| `[report]` | 回報開關、月份、日期、文字、指定對象 |
| `[weekly]` | Discord 週報：開關、星期幾、往前幾天、是否附截圖 |
| `[billing]` | 瓦斯公司、每度單價、基本費、幾個月一期、官方說明連結（單價和基本費也能在儀表板改） |
| `[dashboard]` | 儀表板 host / port（8788） |
| `[storage]` | 資料與樣本資料夾 |

`.env`：`RTSP_URL`、`LINE_CHANNEL_SECRET`、`LINE_CHANNEL_ACCESS_TOKEN`、`LINE_ALLOWED_IDS`（建議填入，限制誰能查詢）、`DISCORD_WEBHOOK_URL`（選填，Discord 週報）。

預覽 / 補發週報：`uv run python -m gas_meter weekly`（加 `--send` 才會發）。

## 版本

版本號在 `pyproject.toml` 與 `gas_meter/__init__.py`（目前 0.10.1），儀表板標題旁會顯示版本與建置時間。

---

<a id="english"></a>

# 🔥 Gas Meter Helper (gas_camera): Home Digital Twin, Gas Edition — English

[中文](#top) ｜ **English**

A TP-Link Tapo C100 camera pointed at a household gas meter reads the meter automatically.
Ask a LINE bot "報瓦斯" ("report gas") and it replies with the reading and a snapshot. It also records the
reading every day at noon, pushes a report to LINE on the 24th of every even month (the billing cycle),
posts a weekly summary to Discord every Monday, and has a web dashboard with usage charts and a gas bill estimate.

## Why?

In our apartment building, gas meter readings were collected with a sheet of paper taped up in the elevator —
every household had to read its own meter and go write the number down, and anyone who missed it had to add the
meter reader on LINE and report there.

### Why only gas?

Why only gas? Electricity and water meters are outdoors, so someone can come and read them; the gas meter is inside
the apartment, so the meter reader cannot visit every home and asks residents to report instead. Smart electricity
meters already report automatically; smart water meters exist but need the whole building to agree, so they are
still rare; and a smart gas meter is unlikely to reach us any time soon — reading a meter by hand costs very little,
while a smart meter costs a lot more, so nobody is in a hurry. On top of that, many of Taiwan's gas companies are
run as a retirement haven for the Veterans Affairs Council: a number of the "Hsin" (欣) gas utilities are VAC
investments whose chairmen and presidents have long been retired generals — the press calls them "gas generals", and the
Control Yuan has investigated it ([The News Lens](https://www.thenewslens.com/article/7122),
[Newtalk](https://newtalk.tw/news/view/2016-12-28/80487)). Nobody there is going to care about smart gas meters.
Rather than wait, I built one.

This project makes the report almost automatic: on reading day the noon reading and a snapshot arrive on LINE,
ready to forward to the meter reader. It also logs usage every day for the dashboard.

## Home digital twin

A digital twin is a digital model kept in sync with the physical home, so its energy state can be seen, analysed
and acted upon. A home has three utility lines: water, electricity and gas.

**Home digital twin**: this project is the gas part of a "digital twin" of our home's water, electricity and gas.
The goal is to turn the physical meters into data and build a dashboard for monitoring (current reading, failed
reads, unusual usage) and for collecting the data (daily, weekly and monthly usage and cost); water and electricity
will be connected the same way.

| Line | Where the data comes from | Project |
|---|---|---|
| ⚡ Electricity | Taipower smart meter (AMI), one reading every 15 minutes | a sibling project, "Taipower AMI Dashboard", on the same NAS |
| 🔥 Gas | no smart gas meter → a camera watches the meter, OpenCV reads the digits | **this project** |
| 💧 Water | smart water meters need the whole building to agree; still rare | planned |

Electricity has Taipower's AMI to connect to; gas has nothing, so a NT$500 camera becomes our own "smart gas meter".

With only the sheet in the elevator, you have one number every two months. With the camera and the dashboard you
have data every day, suspicious readings flagged as "pending", a Discord reminder when a reading fails, and
something you can actually manage.

## How it is built

Recognition runs entirely on-device with OpenCV template matching: **no AI or OCR API, no per-request cost**.
It runs 24/7 in Docker on a QNAP NAS at home; a Mac is used only for development.

The photos at the top show the real installation, the camera's view, the LINE chat (a redrawn mock-up with the
address hidden) and the live dashboard. The bot, dashboard and docs are in Traditional Chinese.

## Hardware and cost

**Any brand works.** The Tapo C100 supports RTSP / ONVIF streaming on the local network (for NAS, NVR, VLC or smart
home platforms). This project just grabs frames over RTSP with ffmpeg and reads the digits with OpenCV, so any IP
camera with an RTSP stream will do. With a different camera, change `RTSP_URL` in `.env`, re-measure the digit
positions (`[meter]`) and teach the digit samples once.

**About NT$500 in total.** The camera is the only thing this project cost (RTSP cameras are usually under NT$500).
It runs on a NAS we already had (a Mac or any machine that runs Docker works too), LINE replies are free, and there
are no AI / OCR API fees. The metal pole in the photo is for the premium look — about NT$100. XD

## Features

| Feature | Description |
|---|---|
| Ask on LINE | Type 「報瓦斯」 (or 「瓦斯度數」, 「瓦斯表」) in a group or 1:1 chat; the bot replies with the reading and a snapshot in the same chat. Replies are free under the LINE Messaging API |
| Daily log | Reads the meter at 12:00 every day into SQLite (no LINE message); retries every 5 minutes on failure |
| Bimonthly report | On the 24th of Feb/Apr/Jun/Aug/Oct/Dec, the noon reading is pushed to the meter reader's LINE group (picked from a dropdown on the dashboard) and copied to Discord — LINE only if it succeeded (no catch-up); Discord gets a reminder if it failed |
| Weekly Discord summary | Every Monday after the noon reading: each day's reading, usage and estimated cost for today and the previous 7 days, posted to a Discord webhook. If the noon reading failed it still posts what data there is, with a warning |
| Dashboard | Current reading, 7-day / month usage, daily usage chart, trend chart, reading history, latest snapshot, logs; dark by default, with a day/night toggle |
| Manual reports | Three dashboard buttons: report on LINE/Discord now (takes a fresh snapshot first; LINE goes only to your own 1:1 chat, never to groups), and a weekly / 30-day summary to Discord built only from the database (no snapshot) |
| Settings in the browser | Change the schedule, report months / day / message text, gas price and basic fee; applied immediately |
| Decimals | Reads two decimal places (the red drums); digits it is not sure about are left out rather than guessed; teach new digits on the dashboard |
| Plausibility check | A reading may not go down, and the increase must fit past usage (weekdays and weekends tracked separately). Suspicious readings become "pending" and are confirmed later, automatically or by hand |
| Gas bill estimate | Price per m³, cost so far in the current two-month billing period, and a projection to the end of the period, with links to the gas company's official pricing |
| Learns new digits | When a digit it has never seen appears (e.g. the 4 in 1533→1534), it infers the value from the last reading and saves the cell as a new sample; until 0–9 are all known it reads every 2 hours |
| Manual reading | `python -m gas_meter add 2026-10-25 1514` adds a reading from a paper bill as the start of the billing period |

## How it works

1. **Capture**: ffmpeg grabs 8 frames from RTSP `stream1` (1080p), falling back to `stream2` (720p) on timeout.
   A per-pixel median removes noise; a full-resolution image (for decimals) and a 1280×720 image (for integers) are saved.
2. **Integers**: each of the 4 digits is cut from a fixed cell and matched against samples in `templates/0~9`
   (`cv2.matchTemplate`, TM_CCOEFF_NORMED). A low score shows `?`. An upside-down image is rotated automatically.
   For a `?`, it tries every value between the last confirmed reading and the most that could have been used since;
   if only one fits (or the last reading was recent), it is used and the cell is saved as an `auto_` sample. A drum caught mid-roll is never learned.
3. **Decimals**: the red decimal cells are cut from the full-resolution image, upscaled and enhanced with
   local contrast (CLAHE), then matched against `templates/decimal/0~9`. Only confident leading digits are kept.
4. **Check**: compared with the last confirmed reading. Implausible readings are marked "pending";
   jumps above `max_increase` are rejected as misreads.
5. **Store**: written to `data/gas.db`. Only confirmed readings are used for usage and reports.

The billing estimate follows the gas company's formula: bill = basic fee + m³ × price per m³, every two months.

Architecture documentation (arc42, in Chinese): [docs/arc42/](docs/arc42/README.md).

## Quick start (development on a Mac)

```bash
brew install ffmpeg cloudflared
uv sync
cp .env.example .env    # set RTSP_URL (camera account) and the LINE channel secret / access token
```

Replace `<地址>` (address) in `[report] message` in `config.toml` with your own, or change it from the dashboard.

```bash
uv run python -m gas_meter                  # capture and read once
uv run python -m gas_meter --debug          # also write data/debug_cells.png to check the digit cells
uv run python -m gas_meter --image a.jpg    # test with an existing image, no camera
uv run python -m gas_meter templates        # list the integer samples
uv run python -m gas_meter label 1534 --image data/unknown/20261211_090000.jpg   # create integer samples
uv run python -m gas_meter bot --no-line    # daily schedule + dashboard only (http://127.0.0.1:8788)
uv run python -m gas_meter bot              # LINE bot + schedule + dashboard
```

The digit cell positions in `config.toml` (`[meter]`, `[decimal]`) are specific to this camera placement.
For another meter, measure the cells with `--debug` and build your own samples with `label`.

## Production (QNAP NAS + Docker)

`./deploy.sh` sends the code over SSH and rebuilds the container on the NAS. The NAS keeps its own
`config/config.toml`, `data/`, `templates/` and `.env`, which are never overwritten. LINE reaches the bot through a
Cloudflare quick tunnel, so no port forwarding is needed. See the
[deployment view](docs/arc42/07_deployment_view.md) and the [runbook](docs/runbook.md).

## Project layout

```
gas_meter/
  __main__.py      command line
  capture.py       ffmpeg capture, multi-frame median, stream fallback
  digits.py        integer template matching
  learn.py         learns new digits from the last reading
  decimals.py      decimal enhancement and matching
  check.py         plausibility check (usage caps, pending readings)
  billing.py       gas bill estimate
  reading.py       one complete reading
  storage.py       SQLite
  scheduler.py     daily schedule, learning reads
  report.py        bimonthly report
  weekly.py        weekly Discord summary
  line_bot.py      LINE bot, Cloudflare tunnel, starts all services
  dashboard.py     dashboard API (dashboard.html / logs.html are the pages)
  config.py        reads and writes config.toml
templates/         digit samples (0~9, decimal/0~9)
config.toml        all settings, commented
.env.example       secrets template (the real .env is not committed)
Dockerfile, compose.yaml, docker-entrypoint.sh, deploy.sh
docs/              arc42 architecture docs, runbook, images
```

## Configuration

Every setting in `config.toml` has a (Chinese) comment. Sections: `[camera]`, `[meter]`, `[decimal]`, `[learn]`, `[check]`,
`[line]`, `[schedule]`, `[report]`, `[weekly]`, `[billing]`, `[dashboard]`, `[storage]`.
`.env` holds `RTSP_URL`, `LINE_CHANNEL_SECRET`, `LINE_CHANNEL_ACCESS_TOKEN`, `LINE_ALLOWED_IDS`
(recommended: restricts who can query the bot) and optionally `DISCORD_WEBHOOK_URL` (weekly summary).

## Version

The version is in `pyproject.toml` and `gas_meter/__init__.py` (currently 0.10.1); the dashboard shows it next to the title together with the build time.

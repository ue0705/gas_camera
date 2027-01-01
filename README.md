<a id="top"></a>

# 🔥 瓦斯小幫手（gas_camera）：家庭數位孿生・瓦斯篇

**中文** ｜ [English](#english)

用一台對著瓦斯表的 TP-Link Tapo C100 攝影機，自動讀出瓦斯表度數：
每小時自動記錄、每天查一次欣泰帳單、雙月把度數回報到抄表網頁、每週一發一次 Discord 週報，並有網頁儀表板可以隨時看。
辨識在本機完成：OpenCV 樣本比對為主，Tesseract 做離線交叉檢查，**不使用任何雲端 AI / OCR API**。

## 為什麼要做這個？

社區的瓦斯抄表，目前是在電梯裡貼一張紙，叫住戶自己看表、再上去填度數；漏填的還要另外加抄表員的 LINE 回報。

### 為什麼只有瓦斯這麼麻煩？

為什麼只有瓦斯這麼麻煩？電表和水表都裝在戶外，可以派人來抄；瓦斯表裝在室內，抄表員沒辦法進每一戶，只好請住戶自己報。
電表已經有可以自動回傳度數的智慧電表；智慧水表雖然也有，但要整棟住戶同意才能換，目前還不普及；
至於智慧瓦斯表，那更不用談了：台灣的瓦斯公司說穿了就是退輔會的養老天堂。
不少「欣」字頭的瓦斯公司是退輔會轉投資的，董事長、總經理長年由退役將領出任，媒體戲稱「瓦斯將軍」，監察院也調查過
（[關鍵評論網](https://www.thenewslens.com/article/7122)、[新頭殼](https://newtalk.tw/news/view/2016-12-28/80487)）。
這樣的公司不會理你什麼智慧瓦斯表；況且人工抄表一戶成本很低，換一顆智慧表卻貴得多，沒有人急著換。
既然等不到，就自己做一個。

有了這個專案，平常每小時記一筆；雙月回報日會自動把確認過的整數度數送到抄表網頁（要先用 LINE 登入）。儀表板把同一天收成「當天最後一筆減前一天」，看每日用量、走勢和瓦斯費估算。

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
<td width="50%" align="center"><img src="docs/images/dashboard.png" alt="網頁儀表板：目前度數、瓦斯費估算、排程、每日用量與走勢" width="420"><br><sub><b>儀表板</b>：NAS 上的實際畫面，含本期瓦斯費估算、欣泰帳單歷史（舊版畫面）</sub></td>
<td width="50%" align="center"><img src="docs/images/web_report.png" alt="抄表網頁：已填整數度數 1540，並附上瓦斯表照片" width="420"><br><sub><b>抄表網頁</b>：程式自動登入 LINE、填入整數度數（1540）並附上攝影機拍到的瓦斯表照片。電話、地址、社區名稱與表號已打馬賽克。</sub></td>
</tr>
</table>

<sub>照片中的瓦斯表表號與檢定貼紙已打馬賽克。抄表網頁畫面裡的電話、地址、社區名稱與表號也已打馬賽克。</sub>

- 📐 架構文件（arc42）：[docs/arc42/](docs/arc42/README.md)
- 🛠 維運手冊：[docs/runbook.md](docs/runbook.md)
- 🤖 給 Claude Code 的專案說明：[CLAUDE.md](CLAUDE.md)、[.claude/skills/gas-meter/SKILL.md](.claude/skills/gas-meter/SKILL.md)

## 硬體與成本

**不限品牌**：Tapo C100 支援 RTSP / ONVIF 區網串流（可以接 NAS、NVR、VLC 或智慧家庭平台）。
程式只是用 ffmpeg 從 RTSP 抓畫面，再用 OpenCV 把畫面裡的數字讀出來，所以任何支援 RTSP 串流的網路攝影機都能用。
換別的攝影機時，在 `.env` 改 `RTSP_URL`，再重新量數字格子的位置（`[meter]`）、教一次數字樣本就好。

**成本大約五百元**：整個專案只花了這台攝影機的錢（支援 RTSP 的網路攝影機通常五百元內買得到）。
程式跑在家裡原本就有的 NAS（Mac 或任何能跑 Docker 的電腦也行），Discord 通知是免費的，不用付任何 AI / OCR API 費用。
照片裡的鐵桿支架是為了高級感，大概一百元。XD

## 功能

| 功能 | 說明 |
|---|---|
| 每小時紀錄 | 預設每小時整點讀一次存進 SQLite（`[schedule] interval_min`）；失敗只在這個小時內重試，不會跨到下一筆 |
| 欣泰帳單歷史 | 每天參考時間（預設 12:00）過後查一次[帳單查詢頁](https://www.htgas.com.tw/officialweb/OFFICIALWEB/UserQueryQ.aspx)，儀表板顯示每期度數、金額、繳費狀態 |
| 氣價自動更新 | 同一時間看一次[欣泰官網](https://www.htgas.com.tw/)首頁「最新氣費價格」。一般／商業用戶單價變了且生效日已到，就更新設定並發 Discord。`[billing] auto_price` 可關 |
| 雙月回報度數 | 預設雙月 28 日 12:00 過後，用無頭瀏覽器登入 LINE，把最新確認的整數度數送到抄表網頁。每期一次；儀表板可按「立即回報瓦斯度數」。自動和手動送出都會發 Discord |
| Discord 週報 | 每週一參考時間過後發一次：今天和前 7 天的每日度數、用量、估計瓦斯費。每週只發一次 |
| 儀表板 | 目前度數（含最近一次讀取的時間和結果）、風景上的太陽／月亮表情（笑臉＝運作正常，哭臉＝有問題；滑鼠移上去或手機點一下可看各項同步時間）、過去 24 小時 / 7 天 / 30 天用量、每日用量圖、走勢圖（兩週到兩年或全部，含帳單抄表的指針度數）、讀數紀錄（可選 50／100／400 筆）、欣泰帳單歷史、小數辨識（含最新截圖）、執行紀錄；主題可選自動、日間、夜色；預設自動，依林口日出日落切換 |
| 入口頁（`/`） | 左側選單（手機收合成上方橫向 tab）+ iframe，可把家裡其他小幫手（電表、水表、TeslaMate…）的網頁拉進同一個畫面；清單設在 `config.toml` 的 `[[portal.links]]`，沒設定就不顯示；瓦斯儀表板本身在 `/dashboard` |
| 儀表板按鈕 | 「立即讀取一次」、「立即截圖傳到 Discord」、「立即回報瓦斯度數」、「立即更新帳單歷史」、Discord 週報 / 月報（純 DB） |
| 連續讀 30 分鐘 | 儀表板按一下，每分鐘讀一筆、共 30 筆，最後一筆底下算出這段的用量和費用小計。進行中再按一次多 30 分鐘，最多 360 分鐘。提早結束也會算。讀錯會自動排除，不用確認 |
| 線上設定 | 儀表板改排程時間、瓦斯單價、基本費，馬上生效 |
| 小數 | 讀小數點後兩位（看不清楚的位數不猜，顯示 `1533.??`，不當成 `.0`），在儀表板教新數字 |
| 合理性檢查 | 不能變少、增加量要符合過去用量（平日 / 週末分開算）；可疑的標成「待確認」。另外，比上一筆成功讀數倒退或增加快過每小時上限的，存成「可疑」，不算用量 |
| 修正舊讀數 | 儀表板每一列可編輯度數、改成成功或誤讀、或刪除；也能掃描過去倒退的成功讀數並標成可疑 |
| 瓦斯費估算 | 林口區由欣泰石油氣供氣：顯示每立方公尺單價、官網最後核對時間、本期（雙月 20 日抄表）到目前的氣費、照目前速度推估的本期氣費。基本費每月 100 元 |
| 自動學新數字 | 整數出現沒看過的數字（例如 1533→1534 的 4）時，用上一次的度數推出來並自動存成樣本。主排程已經每小時讀時，不再另外每 2 小時多讀 |
| 手動補讀數 | `python -m gas_meter add 2026-10-25 1514` 補一筆帳單上的抄表度數，當作本期瓦斯費的起點 |

## 運作方式

1. **截圖**：ffmpeg 從 RTSP `stream1`（1080p）連上後先丟掉前 9 張（`[camera] warmup_frames`，避開剛連上的花屏），
   再抓 8 張取中位數去雜訊；失敗才改用 `stream2`（720p）。存原始解析度（小數用）與 1280x720（整數用）各一張。
2. **對齊**：可存白天、夜視各一張參考（`set-align-ref --when day` 或 `night`；舊的 `align_ref.png` 仍可用）。平常沿用上次成功的對齊參數（`data/align_state.json`）。連續 3 次整數讀不出來才重跑：特徵點單應 → 模板後備 → 固定位置，切出來的數字窗必須像黑底整數輪。沿用參數這一次讀不出整數時，同一張圖改試固定位置，但不改寫已存參數。沒有參考圖就跳過。
3. **整數**：4 位各切一個固定格子，和 `templates/0~9` 的樣本比對。比對前格子和樣本都做同樣的對比拉齊。某一位沒有整數樣本時，改用同一數字的小數樣本。分數要到 0.85 且比第二名高 0.02 以上（讀錯由後面的合理性檢查把關）。有上一筆時，在上一筆到稍大的候選裡選最符合畫面的整數。滾輪轉到一半時，用小數是否從 `.9` 回到 `.0` 判斷進位。對齊成功後不再把畫面當成上下顛倒。
   同一條整數窗會再送進本機 Tesseract（`[ocr]`，0.24.2 起預設關，開了才會跑；先用單行模式）。兩邊一致會在讀數備註寫「模板與 OCR 一致」；模板有 `?` 而 OCR 四位都讀到時由 OCR 補上（備註寫「OCR 協助」），仍要通過合理性檢查。OCR 有 `?`，或有一位信心不到 90，不否決樣本比對。四位信心都夠但數字不同才整筆不採用。
   有 `?`、而且 OCR 也沒補上時，用上一筆確認讀數推算：範圍內只有一個度數對得上（或距離上次很近）就採用，並把那格存成 `auto_` 樣本；轉到一半的滾輪不學。OCR 補上的位數不會自動學成樣本。
4. **小數**：從原始解析度切出紅色小數格、放大、局部對比增強（CLAHE），和 `templates/decimal/0~9` 比對；只保留有把握的位數。
5. **檢查**：和上一筆確認讀數比較；不合理的標成「待確認」，超過 `max_increase` 的判定誤讀。
6. **記錄**：寫進 `data/gas.db`。只有確認過的讀數會拿來算用量和回報。

細節見 [arc42 第 8 章](docs/arc42/08_crosscutting_concepts.md)。

## 快速開始（Mac 開發環境）

```bash
brew install ffmpeg
uv sync
cp .env.example .env    # 填入攝影機帳戶的 RTSP_URL、欣泰帳號、Discord Webhook
```

```bash
uv run python -m gas_meter                  # 截圖並辨識一次
uv run python -m gas_meter --debug          # 另外輸出 data/debug_cells.png，檢查格子有沒有對準
uv run python -m gas_meter --image a.jpg    # 用現有圖片測試，不連攝影機
uv run python -m gas_meter templates        # 列出有哪些整數樣本
uv run python -m gas_meter templates-fix    # 預覽：用已確認讀數重切樣本
uv run python -m gas_meter eval --data DIR  # 用資料集離線評估辨識
uv run python -m gas_meter label 1534 --image data/unknown/20261211_090000.jpg   # 建立整數樣本
uv run python -m gas_meter htgas            # 查一次欣泰帳單歷史
uv run python -m gas_meter gasline-report --dry-run   # 登入抄表網頁、填度數、截圖，不送出
uv run python -m gas_meter gasline-report            # 真的把最新確認度數送出
uv run python -m gas_meter set-align-ref                 # 用現在的畫面存對齊參考（格子要先對得上）
uv run python -m gas_meter set-align-ref --image a.jpg  # 用一張舊的成功截圖存參考
uv run python -m gas_meter test-align                    # 試對齊，存 data/align_debug.jpg，不寫資料庫
uv run python -m gas_meter run              # 啟動排程 + 儀表板 + Discord + 欣泰（正式環境在 NAS）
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
  boost.py         連續讀取 30 分鐘與小計
  decimals.py      小數增強與比對
  check.py         合理性檢查（歷史用量上限、待確認處理）
  billing.py       瓦斯費估算（單價、基本費、本期與推估）
  gasprice.py      每天核對欣泰官網氣價，必要時更新設定
  reading.py       一次完整讀數流程
  storage.py       SQLite
  scheduler.py     每小時排程（或每天固定時刻）、學習用讀數
  weekly.py        Discord 週報
  htgas.py         欣泰石油氣：帳單歷史查詢（驗證碼用 ddddocr）
  gasline.py       雙月回報：LINE 登入後把整數度數送到抄表網頁
  app.py           啟動入口：排程 + 儀表板 + Discord + 欣泰 + 瓦斯回報
  health.py        儀表板整體健康狀態（讀表、每日同步、雙月回報）
  sun.py           林口日出日落（自動主題用）
  dashboard.py     儀表板 API（dashboard.html / logs.html / portal.html 是網頁）
  config.py        設定檔讀寫
templates/         數字樣本（0~9、decimal/0~9）
config.toml        所有參數（有註解）
.env.example       機密範本（實際的 .env 不進版控）
Dockerfile, compose.yaml, docker-entrypoint.sh, deploy.sh
docs/              arc42 架構文件、維運手冊
```

## 設定

`config.toml` 每一項都有中文註解。主要區段：

| 區段 | 內容 |
|---|---|
| `[camera]` | 串流（`stream` / `fallback_stream`）、逾時、重試、暖機先丟幾張（`warmup_frames`，預設 9）、一次抓幾張（`frames`） |
| `[meter]` | 整數格子位置（1280x720 座標）、比對門檻、`max_increase` |
| `[align]` | 讀數前對齊：開關、模板搜尋半徑（0 = 整張圖）、最低分數、參考圖外擴、縮放範圍。沒有參考圖或不採用時不移動格子 |
| `[decimal]` | 小數格子位置、讀幾位、比對門檻 |
| `[learn]` | 自動學新數字：開關、多讀的間隔、門檻 |
| `[check]` | 合理性檢查：暖機天數、寬鬆上限、倍數、下限、容許誤差 |
| `[sanity]` | 倒退與每小時增加上限（沒有這個區段時用預設：每小時最多 2 度、至少留 0.5 度、倒退容許 0.05） |
| `[schedule]` | 讀表間隔（預設 60 分鐘）、參考時間、重試、連續失敗提醒、啟動補做 |
| `[weekly]` | Discord 週報：開關、星期幾、往前幾天、是否附截圖 |
| `[htgas]` | 欣泰帳單查詢（開關、驗證碼重試次數） |
| `[htgas.read_day]` | 抄表日的月份、日期（預設雙月 20 日），用來分計費期間 |
| `[gasline]` | 雙月回報：開關、網址、月份、日期、時刻、當天重試次數。沒有這個區段或網址空白就閒置 |
| `[billing]` | 瓦斯公司、每度單價、基本費、幾個月一期、是否每天自動核對官網氣價（`auto_price`，預設開）、官方說明連結（單價和基本費也能在儀表板改） |
| `[dashboard]` | 儀表板 host / port（8788） |
| `[portal]` | 入口頁左側選單要拉進來的其他小幫手，`[[portal.links]]` 清單（`label`、`emoji`、`url`、`new_tab`）；要加新的就多加一段，url 留空或不寫就不顯示；`new_tab = true` 改成開新分頁（不嵌 iframe），給不准被別的網頁嵌入（X-Frame-Options／CSP frame-ancestors）又改不了設定的頁面用 |
| `[storage]` | 資料與樣本資料夾 |

`.env`：`RTSP_URL`、`DISCORD_WEBHOOK_URL`（Discord 通知）、`HTGAS_USER_NO`（9 碼）、`HTGAS_USER_NAME`（戶名）、`GASLINE_LINE_EMAIL`、`GASLINE_LINE_PASSWORD`（抄表網頁的 LINE 登入）。

預覽 / 補發週報：`uv run python -m gas_meter weekly`（加 `--send` 才會發）。

## 版本

版本號在 `pyproject.toml` 與 `gas_meter/__init__.py`（目前 0.32.3），儀表板標題旁會顯示版本與建置時間。變更紀錄見 [docs/CHANGELOG.md](docs/CHANGELOG.md)。

---

<a id="english"></a>

# 🔥 Gas Meter Helper (gas_camera): Home Digital Twin, Gas Edition — English

[中文](#top) ｜ **English**

A TP-Link Tapo C100 camera pointed at a household gas meter reads the meter automatically.
It records a reading every hour, fetches the gas bill history once a day, submits the confirmed integer reading
to the meter-reading webpage every two months, posts a weekly summary to Discord once every Monday, and has a
web dashboard with usage charts and a gas bill estimate.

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

With this project the current reading and a photo of the meter are always on the dashboard. On the bimonthly
reporting day it logs into the meter-reading webpage with LINE and submits the confirmed integer reading, with
the meter photo attached. It also logs usage every day.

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

Recognition runs on-device: OpenCV template matching, cross-checked by a local Tesseract install. **No cloud AI or OCR API, no per-request cost**.
It runs 24/7 in Docker on a QNAP NAS at home; a Mac is used only for development.

<table>
<tr>
<td width="50%" align="center"><img src="docs/images/setup.jpg" alt="Tapo C100 mounted in front of the gas meter" width="420"><br><sub><b>Installation</b>: Tapo C100 on a bracket, aimed at the digit window (reading 1467 when photographed)</sub></td>
<td width="50%" align="center"><img src="docs/images/camera.jpg" alt="Camera view of the gas meter, reading 1533.46" width="420"><br><sub><b>Camera view</b>: integer 1533 from the 1280×720 frame; decimals .46 from the original 1080p frame after enhancement</sub></td>
</tr>
<tr>
<td width="50%" align="center"><img src="docs/images/dashboard.png" alt="Web dashboard: current reading, bill estimate, schedule, daily usage and trend" width="420"><br><sub><b>Dashboard</b>: live view on the NAS, including the current-period bill estimate and Hsin-Tai bill history (older screenshot)</sub></td>
<td width="50%" align="center"><img src="docs/images/web_report.png" alt="Meter-reading page filled with integer reading 1540 and a photo of the gas meter" width="420"><br><sub><b>Meter-reading page</b>: the program logs into LINE, fills in the integer reading (1540), and attaches the camera photo of the gas meter. Phone, address, community name and meter serial are mosaicked.</sub></td>
</tr>
</table>

<sub>Meter serial numbers and inspection stickers in the photos are mosaicked. Phone, address, community name and meter serial on the meter-reading page are mosaicked too.</sub>

The dashboard and docs are in Traditional Chinese.

## Hardware and cost

**Any brand works.** The Tapo C100 supports RTSP / ONVIF streaming on the local network (for NAS, NVR, VLC or smart
home platforms). This project just grabs frames over RTSP with ffmpeg and reads the digits with OpenCV, so any IP
camera with an RTSP stream will do. With a different camera, change `RTSP_URL` in `.env`, re-measure the digit
positions (`[meter]`) and teach the digit samples once.

**About NT$500 in total.** The camera is the only thing this project cost (RTSP cameras are usually under NT$500).
It runs on a NAS we already had (a Mac or any machine that runs Docker works too). Discord notifications
are free, and there are no AI / OCR API fees. The metal pole in the photo is for the
premium look — about NT$100. XD

## Features

| Feature | Description |
|---|---|
| Hourly log | Reads the meter at the top of every hour into SQLite (`[schedule] interval_min`, default 60). Retries stay inside that hour so they don't overlap the next slot |
| Bill history | Once a day, after the anchor time (default 12:00), pulls the [bill query page](https://www.htgas.com.tw/officialweb/OFFICIALWEB/UserQueryQ.aspx) |
| Bimonthly reading submission | After 12:00 on the 28th of even months (default), a headless browser logs into LINE and submits the latest confirmed integer reading to the meter-reading webpage, with the meter photo. Once per period. The dashboard button is "立即回報瓦斯度數". Automatic and manual submissions both notify Discord |
| Weekly Discord summary | Once every Monday after the anchor time: each day's reading, usage and estimated cost for today and the previous 7 days |
| Dashboard | Current reading (with the time and result of the last read), usage over the past 24 hours / 7 days / 30 days, daily usage chart, trend chart, reading history, latest snapshot, Hsin-Tai bill history, logs; dark by default, with a day/night toggle |
| Dashboard buttons | "Read now", "Snapshot to Discord", "Submit gas reading now", "Refresh bill history", and manual Discord weekly / 30-day summaries |
| Settings in the browser | Change the schedule, gas price and basic fee; applied immediately |
| Decimals | Reads two decimal places (the red drums); digits it is not sure about are left out rather than guessed; teach new digits on the dashboard |
| Plausibility check | A reading may not go down, and the increase must fit past usage. A value that goes backwards or rises faster than the hourly cap is saved as "suspect" and left out of usage. Past rows can be edited or deleted on the dashboard |
| Gas bill estimate | Price per m³, cost so far in the current two-month billing period, and a projection to the end of the period, with links to the gas company's official pricing |
| Learns new digits | When a digit it has never seen appears (e.g. the 4 in 1533→1534), it infers the value from the last reading and saves the cell as a new sample. Extra reads every 2 hours stop once the main schedule is already that frequent |
| Manual reading | `python -m gas_meter add 2026-10-25 1514` adds a reading from a paper bill as the start of the billing period |

## How it works

1. **Capture**: after the RTSP session starts, ffmpeg discards the first 9 frames (`[camera] warmup_frames`) so a late keyframe cannot leave a corrupt picture, then grabs 8 frames from `stream1` (1080p), falling back to `stream2` (720p) on timeout.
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
brew install ffmpeg
uv sync
cp .env.example .env    # RTSP_URL, DISCORD_WEBHOOK_URL, HTGAS_USER_* (see .env.example comments)
```

```bash
uv run python -m gas_meter                  # capture and read once
uv run python -m gas_meter --debug          # also write data/debug_cells.png to check the digit cells
uv run python -m gas_meter --image a.jpg    # test with an existing image, no camera
uv run python -m gas_meter templates        # list the integer samples
uv run python -m gas_meter label 1534 --image data/unknown/20261211_090000.jpg   # create integer samples
uv run python -m gas_meter htgas            # fetch bill history once
uv run python -m gas_meter run              # schedule + dashboard + Discord + Hsin-Tai
```

The digit cell positions in `config.toml` (`[meter]`, `[decimal]`) are specific to this camera placement.
For another meter, measure the cells with `--debug` and build your own samples with `label`.

## Production (QNAP NAS + Docker)

`./deploy.sh` sends the code over SSH and rebuilds the container on the NAS. The NAS keeps its own
`config/config.toml`, `data/`, `templates/` and `.env`, which are never overwritten. The dashboard is on the LAN
only (no port forwarding, no public tunnel). See the
[deployment view](docs/arc42/07_deployment_view.md) and the [runbook](docs/runbook.md).

## Project layout

```
gas_meter/
  __main__.py      command line
  capture.py       ffmpeg capture, multi-frame median, stream fallback
  digits.py        integer template matching
  learn.py         learns new digits from the last reading
  boost.py         30-minute burst reading with subtotal
  decimals.py      decimal enhancement and matching
  check.py         plausibility check (usage caps, pending readings)
  billing.py       gas bill estimate
  reading.py       one complete reading
  storage.py       SQLite
  scheduler.py     hourly schedule (or fixed daily times), learning reads
  weekly.py        weekly Discord summary
  htgas.py         Hsin-Tai gas: bill history (ddddocr CAPTCHA)
  app.py           entry point: schedule + dashboard + Discord + Hsin-Tai
  dashboard.py     dashboard API (dashboard.html / logs.html / portal.html are the pages)
  config.py        reads and writes config.toml
templates/         digit samples (0~9, decimal/0~9)
config.toml        all settings, commented
.env.example       secrets template (the real .env is not committed)
Dockerfile, compose.yaml, docker-entrypoint.sh, deploy.sh
docs/              arc42 architecture docs, runbook, images
```

## Configuration

Every setting in `config.toml` has a (Chinese) comment. Sections: `[camera]`, `[meter]`, `[decimal]`, `[learn]`, `[check]`,
`[schedule]`, `[weekly]`, `[htgas]`, `[htgas.read_day]`, `[billing]`, `[dashboard]`, `[storage]`.
`.env` holds `RTSP_URL`, `DISCORD_WEBHOOK_URL`, `HTGAS_USER_NO` (9 digits) and `HTGAS_USER_NAME`.

## Version

The version is in `pyproject.toml` and `gas_meter/__init__.py` (currently 0.10.1); the dashboard shows it next to the title together with the build time.

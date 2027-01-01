# 瓦斯表小幫手 — 架構文件（arc42）

這份文件依照 [arc42](https://arc42.org) 範本撰寫，描述「瓦斯表小幫手」的目標、限制、架構與決策。
程式怎麼用請看專案根目錄的 [README](../../README.md)；日常維運步驟請看 [維運手冊](../runbook.md)。

| 章節 | 內容 |
|---|---|
| [1. 簡介與目標](01_introduction_and_goals.md) | 要解決什麼問題、品質目標、利害關係人 |
| [2. 架構限制](02_architecture_constraints.md) | 硬體、外部服務、費用、環境上的限制 |
| [3. 系統範圍與情境](03_context_and_scope.md) | 系統和外部（攝影機、Discord、欣泰石油氣、使用者）的邊界 |
| [4. 解決方案策略](04_solution_strategy.md) | 關鍵技術選擇的總覽 |
| [5. 建構區塊視圖](05_building_block_view.md) | 模組拆分與職責 |
| [6. 執行期視圖](06_runtime_view.md) | 主要情境的流程（每日排程、Discord 週報、教數字） |
| [7. 部署視圖](07_deployment_view.md) | QNAP NAS 上的 Docker 部署 |
| [8. 跨領域概念](08_crosscutting_concepts.md) | 座標系統、辨識、合理性檢查、設定、記錄、安全 |
| [9. 架構決策](09_architecture_decisions.md) | ADR：為什麼這樣做 |
| [10. 品質需求](10_quality_requirements.md) | 品質樹與情境 |
| [11. 風險與技術債](11_risks_and_technical_debt.md) | 已知風險與待改進項目 |
| [12. 術語表](12_glossary.md) | 名詞解釋 |

文件版本對應程式版本 `0.22.0`（`gas_meter/__init__.py`）。改架構時請一起更新相關章節。

> **v0.32.3（2027-01-01）**：主題增加「自動」，依林口日出日落切換日間／夜色。
> **v0.32.2（2027-01-01）**：太陽／月亮改用自訂同步卡片，列出各項最後執行與成功時間。
> **v0.32.1（2027-01-01）**：儀表板太陽／月亮用笑臉或哭臉表示整體是否正常；`/api/data` 提供 `health`。
> **v0.31.5（2026-12-31）**：RTSP 截圖連上後先丟掉前 9 張（`[camera] warmup_frames`），再取後面的畫面做中位數合成。
> **v0.14.0（2026-12-14）**：比上一筆成功讀數倒退或增加過快的，存成 `suspect`，不算用量。儀表板可編輯或刪除舊讀數，也可掃描過去的成功讀數。
> **v0.31.0（2026-12-29）**：基本費改為每月 100 元；每天核對欣泰官網氣價，有變動就更新設定並通知。
> **v0.30.0（2026-12-29）**：恢復雙月自動回報，改送到抄表網頁（LINE 登入、`[gasline]`、Playwright）。舊的欣泰自報頁不再使用。
> **v0.29.0（2026-12-29）**：移除自動自報度數（`submit` 指令、`/api/htgas/submit`、`[htgas.submit]`），改由別的工具回報。帳單查詢照舊；抄表日設定改名 `[htgas.read_day]`。
> **v0.13.0（2026-12-14）**：排程改成每小時一筆（`[schedule] interval_min`）。週報仍每週一次、欣泰帳單仍每天一次、自報度數仍每期在 20 日中午過後送一次。合理性檢查不再把不到一天的間隔放大成一整天。
> **v0.12.0（2026-12-13）大改**：拆掉 LINE Bot 與 Cloudflare 臨時通道；瓦斯公司回報改走欣泰「自報度數」網頁（雙月 20 日自動送、`htgas.submit_reading`）；啟動命令 `bot` → `run`。
> 第 3 / 4 / 6 / 7 / 8 / 9 / 11 / 12 章還保留舊版脈絡（提到 LINE / cloudflared），待下一輪小整理；最新規則見第 5 章與根目錄的 [CLAUDE.md](../../CLAUDE.md)、[.claude/skills/gas-meter/SKILL.md](../../.claude/skills/gas-meter/SKILL.md)。

"""排程 + 網頁儀表板 + Discord 週報 + 欣泰帳單查詢 + 雙月瓦斯度數回報的啟動入口。

啟動：uv run python -m gas_meter run

和舊版的差別：這一版拿掉了 LINE Bot（連同 Cloudflare 臨時通道）。
所有通知改走 Discord Webhook（[weekly]，.env 的 DISCORD_WEBHOOK_URL）。
0.30.0 起，雙月回報日會自動把確認過的整數度數送到抄表網頁（[gasline]，LINE 登入）。
"""

import logging
import socket
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import Config, load_section

log = logging.getLogger("gas_bot")  # 日誌名稱保留 "gas_bot"，舊的 data/gas.log 讀寫規則不變


def setup_logging(cfg: Config) -> None:
    """同時印在畫面上（docker logs 看得到）和寫進 data/gas.log（儀表板「執行紀錄」看得到）。"""
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="%m/%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    file = RotatingFileHandler(cfg.data_dir / "gas.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    file.setFormatter(fmt)
    root.handlers[:] = [console, file]
    logging.getLogger("werkzeug").setLevel(logging.WARNING)  # 不記每一次網頁請求，紀錄比較乾淨


def _ensure_port_free(port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", port)) == 0:
            raise SystemExit(f"port {port} 已經有程式在用，瓦斯小幫手可能已經在執行了。\n"
                             f"查看是誰：lsof -iTCP:{port} -sTCP:LISTEN")


def _run_htgas_sync(cfg: Config) -> None:
    """查一次欣泰帳單；背景執行緒，不擋主流程、錯誤只記 log。呼叫端要自己擋成一天一次。"""
    def job():
        try:
            from . import htgas
            htgas.run_sync(cfg)
        except Exception:  # noqa: BLE001
            log.exception("欣泰帳單查詢執行緒錯誤")
    threading.Thread(target=job, daemon=True, name="htgas-sync").start()


def _notify_once(cfg: Config, webhook: str, key: str, content: str) -> None:
    """同一天同一種提醒只發一則。先記下再送，失敗也不要下一個小時再發一次。"""
    from .storage import add_notice, notice_sent
    from .weekly import send_discord
    if notice_sent(cfg.data_dir, key):
        return
    if not webhook:
        log.warning("%s（沒有 Discord，不發）", content.replace("\n", " "))
        add_notice(cfg.data_dir, key, "sent", "沒有 Discord")
        return
    add_notice(cfg.data_dir, key, "sent", "")
    err = send_discord(webhook, content)
    if err:
        log.error("Discord 提醒發送失敗：%s", err)


def _run_gasline_report(cfg: Config, today, auto: bool = True) -> None:
    """背景把最新確認度數送到抄表網頁。失敗的 Discord 一天只發一則；期間未開另外講清楚。"""
    def job():
        from . import gasline
        from .storage import add_notice, notice_sent
        from .weekly import WeeklyReporter
        try:
            settings = gasline.load_settings()
            webhook = WeeklyReporter(cfg).ws.webhook
            period = gasline.period_key(today, settings) or today.strftime("%Y-%m")

            def on_verify(code: str) -> None:
                gasline.notify_discord(webhook, gasline.discord_verify_text(code, settings.verify_wait_sec))

            result = gasline.run_report(cfg, dry_run=False, period=period, on_verify=on_verify)
            if result.error == "already_submitted":
                return
            photo = Path(result.photo_path) if result.photo_path else None
            if result.outcome == "not_open":
                key = f"gasline-not-open-{today.isoformat()}"
                if not notice_sent(cfg.data_dir, key):
                    add_notice(cfg.data_dir, key, "sent", result.message)
                    gasline.notify_discord(webhook, gasline.discord_result_text(result, today, auto), photo)
                log.info("瓦斯回報：目前不是回報期間")
                return
            if result.ok:
                gasline.notify_discord(webhook, gasline.discord_result_text(result, today, auto), photo)
                log.info("瓦斯回報：已送出 %s m³", result.reading)
                return
            key = f"gasline-fail-{today.isoformat()}"
            if not notice_sent(cfg.data_dir, key):
                add_notice(cfg.data_dir, key, "sent", result.message)
                gasline.notify_discord(webhook, gasline.discord_result_text(result, today, auto), photo)
            log.warning("瓦斯回報失敗：%s", result.message)
        except Exception:  # noqa: BLE001
            log.exception("瓦斯回報執行緒錯誤")
    threading.Thread(target=job, daemon=True, name="gasline-report").start()


def handle_scheduled_run(cfg: Config, weekly, run) -> None:
    """一個時段讀完之後：週報每週一次、帳單每天一次、回報日再自動送度數。

    run.skipped（這個時段已經有紀錄）不是讀數失敗，不會發「讀表沒成功」的警告。
    連續失敗的 Discord 提醒一天最多一則。
    """
    from .scheduler import anchor_hm, plan_side_effects
    from .scheduler import _parse_times
    from .storage import add_notice, htgas_sync_status, notice_sent
    from .config import load_section

    today = run.slot_start.date()
    sched = load_section("schedule")
    anchor = anchor_hm(_parse_times(sched.get("daily_times", ["12:00"])))
    alert_after = int(sched.get("failure_alert_after", 3))
    last_try = (htgas_sync_status(cfg.data_dir).get("last_try_at") or "")[:10]
    bill_checked = last_try == today.isoformat() or notice_sent(cfg.data_dir, f"htgas-sync-{today.isoformat()}")
    read_ok = run.outcome is not None and run.outcome.ok and run.outcome.number is not None
    pending = run.outcome is not None and run.outcome.status == "pending"
    plan = plan_side_effects(
        slot_start_at=run.slot_start, anchor=anchor,
        weekday_is_report_day=bool(weekly.ws.enabled and today.isoweekday() == weekly.ws.weekday),
        weekly_already_sent=notice_sent(cfg.data_dir, f"weekly-{today.isoformat()}"),
        bill_checked_today=bill_checked,
        read_ok=read_ok, skipped=run.skipped, pending=pending,
        failure_streak=run.failure_streak, alert_after=alert_after,
        failure_alert_sent=notice_sent(cfg.data_dir, f"read-fail-{today.isoformat()}"),
    )
    if plan.weekly:
        weekly.on_scheduled_reading(run.outcome)
    if plan.bill_sync:
        add_notice(cfg.data_dir, f"htgas-sync-{today.isoformat()}", "sent", "已排程")
        _run_htgas_sync(cfg)
    webhook = weekly.ws.webhook
    if plan.failure_alert:
        status = run.outcome.status if run.outcome else "沒有讀取"
        _notify_once(cfg, webhook, f"read-fail-{today.isoformat()}",
                     (f"⚠️ 瓦斯表連續 {run.failure_streak} 次排程讀數失敗（最近一次：{status}）。"
                      f"請看儀表板的執行紀錄。今天不會再重複提醒。"))
    _maybe_gasline_report(cfg, run)


def _maybe_gasline_report(cfg: Config, run) -> None:
    """回報日、設定時刻過後：還沒送成功就試一次。沒設帳密就閒置，不每小時吵。"""
    from . import gasline
    from .storage import (gasline_attempts_on, gasline_report_done, last_gasline_attempt_at)

    settings = gasline.load_settings()
    today = run.slot_start.date()
    period = gasline.period_key(today, settings)
    decision = gasline.plan_auto_report(
        settings=settings, slot_start=run.slot_start,
        already_done=bool(period) and gasline_report_done(cfg.data_dir, period),
        attempts_today=gasline_attempts_on(cfg.data_dir, today),
        last_attempt_at=last_gasline_attempt_at(cfg.data_dir),
        running=gasline.is_running(),
    )
    if decision != "attempt":
        return
    if gasline.latest_confirmed_int(cfg.data_dir) is None:
        log.warning("瓦斯回報：還沒有確認過的成功讀數，這次先不送")
        return
    _run_gasline_report(cfg, today, auto=True)


def start_background_services(cfg: Config) -> None:
    """每小時排程 + 網頁儀表板 + Discord 週報 + 欣泰自動查帳單 + 雙月瓦斯回報。"""
    from werkzeug.serving import make_server

    from .dashboard import Services, create_dashboard
    from .scheduler import DailyScheduler, LearnScheduler
    from .weekly import WeeklyReporter

    weekly = WeeklyReporter(cfg)
    log.info(weekly.describe())

    def on_done(run):
        # 週報每週一次、帳單每天一次；略過的時段不會當成讀數失敗
        handle_scheduled_run(cfg, weekly, run)

    scheduler = DailyScheduler(cfg, on_done)
    scheduler.start()
    LearnScheduler(cfg).start()

    d = load_section("dashboard")
    if not d.get("enabled", True):
        return
    host, port = str(d.get("host", "0.0.0.0")), int(d.get("port", 8788))
    _ensure_port_free(port)
    services = Services(cfg=cfg, scheduler=scheduler, weekly=weekly)
    server = make_server(host, port, create_dashboard(cfg, services), threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True, name="dashboard").start()
    log.info("📊 儀表板：http://127.0.0.1:%d%s", port,
             "（其他裝置請用這台機器的區域網路 IP）" if host == "0.0.0.0" else "")


def run_app(cfg: Config) -> int:
    """進入點：啟動所有背景服務並 block。Ctrl+C 結束。"""
    setup_logging(cfg)
    start_background_services(cfg)
    from . import gasline
    gs = gasline.load_settings()
    if not gs.enabled:
        log.info("瓦斯回報：已關閉（config.toml [gasline] enabled=false）")
    elif not gs.configured:
        log.info("瓦斯回報：還沒設定網址或 LINE 帳密，先閒置（儀表板會註明）")
    else:
        log.info("瓦斯回報：%s 過後自動送一次（每期一次，失敗當天最多試 %d 次）",
                 gasline.report_day_text(gs), gs.retries)
    log.info("瓦斯小幫手啟動完成（排程 + 儀表板 + Discord + 欣泰 + 瓦斯回報），按 Ctrl+C 結束")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0
